#!/bin/bash
# Startup script of the one-time image BUILD VM (never a grading VM; it handles only the
# curator's own code and competition data). first-run.ps1 passes it as instance metadata.
# The VM has no external address and no SSH session: it reads its inputs from the temporary
# build bucket (its own short-lived service account token, read only), reaches the internet for
# packages through Cloud NAT, and reports each step in guest attributes (namespace cgbuild) and
# on serial port 1. It ends by removing the SSH server and powering off; first-run.ps1 then
# makes the image from its disk and deletes the VM, the bucket and the build network.
set -euo pipefail
MD=http://169.254.169.254/computeMetadata/v1
HDR="Metadata-Flavor: Google"
STEP=start

say() {
  curl -fsS -X PUT -H "$HDR" --data "$2" "$MD/instance/guest-attributes/cgbuild/$1" >/dev/null 2>&1 || true
  echo "CGBUILD $1 $2" > /dev/ttyS0 2>/dev/null || true
  echo "CGBUILD $1 $2"
}
trap 'say state "failed-$STEP"' ERR

BUCKET=$(curl -fsS -H "$HDR" "$MD/instance/attributes/cg-build-bucket")
[[ "$BUCKET" =~ ^[a-z0-9][a-z0-9-]{2,61}[a-z0-9]$ ]]

token() {
  curl -fsS -H "$HDR" "$MD/instance/service-accounts/default/token" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])'
}
fetch() {  # one object of the build bucket to stdout, through Private Google Access
  curl -fsS --retry 5 -H "Authorization: Bearer $(token)" \
    "https://storage.googleapis.com/storage/v1/b/$BUCKET/o/$1?alt=media"
}

STEP=code;      say step code;      mkdir -p /var/tmp/cg; fetch code.tar | tar -C /var/tmp/cg -xf -
STEP=install;   say step install;   bash /var/tmp/cg/image-setup.sh install
STEP=images;    say step images;    fetch images.tar.gz | gzip -d | docker load
STEP=data;      say step data;      fetch data.tar | tar -C / -xf -
STEP=place;     say step place;     bash /var/tmp/cg/image-setup.sh place
STEP=check;     say step check;     python3 -I -B /opt/community-grader/grader_vm.py check-image
STEP=self-test; say step self-test; python3 -I -B /opt/community-grader/grader_vm.py self-test --count 2
STEP=seal;      say step seal;      bash /var/tmp/cg/image-setup.sh seal
say state done
sync
shutdown -h now
