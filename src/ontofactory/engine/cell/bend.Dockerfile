# Use the private context prepared by tools/bend_image.py, never the project checkout.
FROM python:3.14-slim-bookworm@sha256:59f6892d5620527923071f2ae8c374f90a9208728b70ff6e72e80d75ae2dc8ff AS base

# Matching Bookworm development packages only. No Go, package manager or network install.
FROM golang:1.26-bookworm@sha256:d9c68c2c51161e12fd77e4c6320687c9cd86e1af1e3ad6e6cd63ff970641453c AS headers
RUN set -eu; mkdir /sysroot; \
    dpkg-query -L libc6-dev linux-libc-dev libgcc-12-dev | \
        sed -n '/^\/usr\/include\//p; /^\/usr\/lib\//p' | sort -u > /tmp/paths; \
    tar --no-recursion -cf /tmp/sysroot.tar -T /tmp/paths; \
    tar -xf /tmp/sysroot.tar -C /sysroot

FROM base AS kernel
WORKDIR /build
COPY bend2/bendtt.lean .
# Mount only the verified archive from the build context. Keep Lean's modules, build
# tools and generated C out of the runtime (leanc links the Lean runtime statically).
RUN --mount=type=bind,source=lean-4.34.0-linux.tar.zst,target=/input.zst \
    set -eu; \
    python -c "import tarfile; t=tarfile.open('/input.zst','r|zst'); t.extractall('/tmp', filter='data')"; \
    tool=/tmp/lean-4.34.0-linux; "$tool/bin/lean" --version | grep -F 'version 4.34.0,'; \
    "$tool/bin/lean" -c bendtt.c bendtt.lean; "$tool/bin/leanc" -O3 -DNDEBUG bendtt.c -o bendtt; \
    res=/out/clang/lib/clang/22; mkdir -p /out/clang/bin "$res/lib/x86_64-unknown-linux-gnu"; \
    cp "$tool/bin/clang" "$tool/bin/ld.lld" /out/clang/bin/; \
    ln -s ld.lld /out/clang/bin/ld; \
    cp -L "$tool"/lib/libclang-cpp.so.22.1 "$tool"/lib/libLLVM.so.22.1 \
        "$tool"/lib/libc++.so.1 "$tool"/lib/libc++abi.so.1 "$tool"/lib/libunwind.so.1 \
        "$tool"/lib/libatomic.so.1 /out/clang/lib/; \
    cp -a "$tool/include/clang" "$res/include"; \
    cp "$tool/lib/clang/22/lib/x86_64-unknown-linux-gnu/libclang_rt.builtins.a" "$res/lib/x86_64-unknown-linux-gnu/"; \
    cp "$tool/LICENSE" /out/LEAN-LICENSE; cp "$tool/LICENSES" /out/LEAN-LICENSES; \
    mv bendtt /out/; rm -rf "$tool" bendtt.c

FROM base AS cli
ENV DO_NOT_TRACK=1 BUN_CONFIG_NO_TELEMETRY=1
WORKDIR /build
RUN --mount=type=bind,source=bun-linux-x64.zip,target=/input.zip \
    python -c "import zipfile; zipfile.ZipFile('/input.zip').extract('bun-linux-x64/bun', '/build')" \
    && chmod 755 bun-linux-x64/bun && test "$(bun-linux-x64/bun --version)" = 1.4.0
COPY bend2/*.ts ./
COPY bend_inspect.ts ./
# Neither cwd configuration nor a runtime environment override chooses the proof kernel.
RUN set -eu; mkdir /out; \
    for pair in main:bend bend_inspect:inspect; do \
        bun-linux-x64/bun build --compile --no-compile-autoload-dotenv --no-compile-autoload-bunfig \
            --define 'process.env.BENDTT="/opt/bend/bin/bendtt"' --define 'process.env.BEND_NO_TELEMETRY="1"' \
            "./${pair%:*}.ts" --outfile "/out/${pair#*:}"; \
    done

FROM base
ENV BENDTT=/opt/bend/bin/bendtt BEND_LIB=/opt/bend/lib BEND_NO_TELEMETRY=1 \
    DO_NOT_TRACK=1 BUN_CONFIG_NO_TELEMETRY=1 HOME=/nonexistent \
    PATH=/opt/bend/bin:/opt/clang/bin:/usr/local/bin:/usr/bin:/bin
COPY --from=headers /sysroot/ /
COPY --from=kernel /out/clang/ /opt/clang/
COPY --from=kernel /out/LEAN-LICENSE* /opt/clang/
COPY --from=kernel /out/bendtt /opt/bend/bin/bendtt
COPY --from=cli /out/ /opt/bend/bin/
COPY --chmod=0444 LICENSE /opt/bend/LICENSE
COPY --chmod=0444 bend2/base.bend /opt/bend/bend2/base.bend
COPY --chmod=0555 bend2/effs/ /opt/bend/bend2/effs/
RUN chmod 0555 /opt/bend/bend2 && mkdir -p /opt/bend/lib /work
USER 65532:65532
WORKDIR /work
CMD ["/opt/bend/bin/bend", "version"]
