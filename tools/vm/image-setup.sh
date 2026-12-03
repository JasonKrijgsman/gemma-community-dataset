#!/usr/bin/env bash
# Runs as root on the image BUILD VM only (never on a grading VM), called by build-image.sh,
# the build VM's startup script. Phases:
#   install  Docker Engine (containerd image store, like Kernreactor) and gVisor (runsc) as the
#            default runtime. Needs packages from the internet: the temporary build network has
#            Cloud NAT for this one build; grading VMs never reach the internet.
#   place    put the staged grader, index, filtered task rows and systemd unit in place and
#            check every staged file against its SHA-256 list
#   seal     enable the grader unit, remove the SSH server and every key, clean up. The caller
#            then powers off; the image is made from that disk, so it holds no SSH server.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
STAGE=/var/tmp/cg
DATA=/root/gemma-agent/data/gemma-4-developer-agent
OPT=/opt/community-grader

case "${1:-}" in
install)
  apt-get update -q
  apt-get install -y -q ca-certificates curl gnupg python3
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" \
    > /etc/apt/sources.list.d/docker.list
  curl -fsSL https://gvisor.dev/archive.key | gpg --dearmor --yes -o /etc/apt/keyrings/gvisor.gpg
  echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/gvisor.gpg] https://storage.googleapis.com/gvisor/releases release main" \
    > /etc/apt/sources.list.d/gvisor.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io runsc
  mkdir -p /etc/docker
  cat > /etc/docker/daemon.json <<'EOF'
{
  "default-runtime": "runsc",
  "runtimes": {"runsc": {"path": "/usr/bin/runsc"}},
  "features": {"containerd-snapshotter": true},
  "log-driver": "local"
}
EOF
  systemctl restart docker
  test "$(docker info --format '{{.DefaultRuntime}}')" = runsc
  echo "PASS install: $(docker --version); $(runsc --version | head -1); default runtime runsc"
  ;;
place)
  (cd / && sha256sum -c --quiet "$STAGE/data.sha256")
  echo "PASS staged files match their SHA-256 list"
  install -d -m 0755 "$OPT"
  install -m 0644 "$STAGE/regrade.py" "$STAGE/grader_vm.py" "$STAGE/competition-index.json" "$STAGE/images.txt" "$OPT/"
  install -m 0644 "$STAGE/tasks.jsonl" "$DATA/tasks.jsonl"
  install -m 0644 "$STAGE/community-grader.service" /etc/systemd/system/community-grader.service
  while read -r img; do
    [ -n "$img" ] || continue
    test "$(docker image inspect --format '{{.Id}}' "$img")" = "$img"
    docker tag "$img" "community-grader-pin:${img:7:12}"   # a name, so no cleanup removes it
  done < "$OPT/images.txt"
  echo "PASS grader, index, task rows, unit and images in place"
  ;;
seal)
  systemctl daemon-reload
  systemctl enable community-grader.service
  systemctl disable unattended-upgrades.service apt-daily.timer apt-daily-upgrade.timer 2>/dev/null || true
  systemctl stop ssh.socket ssh.service 2>/dev/null || true
  apt-get purge -y -q openssh-server openssh-sftp-server
  test ! -e /usr/sbin/sshd
  apt-get clean
  rm -rf /var/lib/community-grader /home/*/.ssh /root/.ssh /etc/ssh/ssh_host_* /var/tmp/cg
  cloud-init clean --logs >/dev/null 2>&1 || true
  echo "PASS seal: grader unit enabled, no SSH server, no keys, no staging files"
  ;;
*)
  echo "usage: image-setup.sh install|place|seal" >&2
  exit 2
  ;;
esac
