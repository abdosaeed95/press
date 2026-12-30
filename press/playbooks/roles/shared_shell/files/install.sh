#!/bin/bash
set -euo pipefail
cd /var/lib/press-shell
exec 9>install.lock
flock -w 60 9
version=v1.19.0
checksum=400ed33374acad0ab938d0462bfcc4b86a972ea0ae36c8caaab2cf9dc9df5d4a
# Include the guest sources, unit and the pinned hypervisor in the rollout revision.
revision=$(sha256sum guest/* vm.json press-shell.service install.sh | sha256sum)
if [[ ! -x root/firecracker || ! -s root/image/initrd.gz || ! -s root/image/vmlinux ||
      ! -f root/vm.json || ! -f /etc/systemd/system/press-shell.service || ! -f revision || $(cat revision) != "$revision" ]]; then
    test "$(uname -m)" = x86_64 && test -c /dev/kvm || { echo 'KVM is required on x86_64'; exit 1; }
    # Defer a new build on busy hosts. Press will retry during the next reconciliation.
    awk '/MemAvailable:/ {exit ($2 < 4194304)}' /proc/meminfo || { echo 'Less than 4 GiB available'; exit 1; }
    awk -v n="$(nproc)" '{exit ($3 >= n * 0.8)}' /proc/loadavg || { echo 'High host load'; exit 1; }

    stage=$(mktemp -d)
    trap 'rm -r -- "$stage"' EXIT
    asset=firecracker-$version-x86_64
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --max-time 240 \
        "https://github.com/firecracker-microvm/firecracker/releases/download/$version/$asset.tgz" \
        -o "$stage/firecracker.tgz"
    echo "$checksum  $stage/firecracker.tgz" | sha256sum -c -
    tar -xzf "$stage/firecracker.tgz" -C "$stage" --strip-components=1 "release-$version-x86_64/$asset"
    DOCKER_BUILDKIT=1 docker build --no-cache --output "type=local,dest=$stage/image" guest
    install -m 0755 "$stage/$asset" root/firecracker.new
    install -m 0644 "$stage/image/"{vmlinux,initrd.gz} root/image/
    install -m 0644 vm.json root/
    mv root/firecracker.new root/firecracker
    install -m 0644 press-shell.service /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable press-shell.service
    systemctl restart press-shell.service
    printf '%s\n' "$revision" > revision
    echo installed
else
    systemctl enable --now press-shell.service
fi
