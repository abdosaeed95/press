# Build only the kernel and a disposable RAM filesystem. No container runs on the host at job time.
FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c AS build
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends \
        bubblewrap nodejs python3 python3-seccomp lz4 kmod cpio && \
    apt-get download "$(apt-cache depends linux-image-cloud-amd64 | awk '/Depends: linux-image-/{print $2; exit}')" && \
    dpkg-deb -x linux-image*.deb /build/linux && \
    cp -r linux/lib/modules /lib/ && \
    depmod -a "$(ls /lib/modules)" && \
    rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man /usr/share/locale
COPY build.py .
RUN python3 build.py
COPY instance_api.py /usr/lib/python3/dist-packages/instance_api.py
COPY init worker.py /
RUN chmod 0755 /init && cd / && \
    find bin etc init filter.bpf lib lib64 sbin usr worker.py -xdev ! -path "etc/hosts" ! -path "etc/resolv.conf" ! -path "etc/hostname" -print0 > /build/files && \
    cpio --null -o -H newc < /build/files > /build/initrd && gzip -1 /build/initrd

FROM scratch
COPY --from=build /build/vmlinux /build/initrd.gz /
