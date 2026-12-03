#!/usr/bin/env bash
# At home in WSL (Ubuntu-24.04, user root): writes the image build's inputs to stdout, so that
# first-run.ps1 can stream them into the temporary build bucket without any large temporary
# file (a cmd.exe pipe into `gcloud storage cp -`). Only the curator's own code and competition
# data, never a stranger's file. No SSH is involved anywhere.
#   push-image-data.sh manifest STAGE         write STAGE/data.sha256 for every file to upload
#   push-image-data.sh stream-code STAGE REPO grader, setup script, unit, index, task rows, lists
#   push-image-data.sh stream-images STAGE    the grading images (docker save, gzip)
#   push-image-data.sh stream-data STAGE      competition data, seals and grader environment (tar)
# STAGE holds what `grader_vm.py make-index` wrote (index, filtered task rows, upload list,
# image list).
set -euo pipefail

stage=${2:-}
if [ -z "$stage" ] || [ ! -f "$stage/upload-list.txt" ]; then
  echo "usage: push-image-data.sh manifest|stream-code|stream-images|stream-data STAGE [REPO]" >&2
  exit 2
fi
mapfile -t paths < "$stage/upload-list.txt"

case "${1:-}" in
manifest)
  (cd / && find "${paths[@]}" -type f -print0 | sort -z | xargs -0 sha256sum) > "$stage/data.sha256"
  echo "PASS manifest: $(wc -l < "$stage/data.sha256") files, $(cd / && du -sch "${paths[@]}" | tail -1 | cut -f1)"
  ;;
stream-code)
  repo=${3:?REPO}
  tar -cf - -C "$repo/tools" regrade.py \
      -C "$repo/tools/vm" grader_vm.py image-setup.sh community-grader.service \
      -C "$stage" competition-index.json tasks.jsonl images.txt data.sha256
  ;;
stream-images)
  mapfile -t images < "$stage/images.txt"
  docker save "${images[@]}" | gzip -1
  ;;
stream-data)
  cd / && tar -cf - "${paths[@]}"
  ;;
*)
  echo "usage: push-image-data.sh manifest|stream-code|stream-images|stream-data STAGE [REPO]" >&2
  exit 2
  ;;
esac
