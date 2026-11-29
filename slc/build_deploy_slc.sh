#!/usr/bin/env bash
# Claims Shield — Brick 3: build the custom SLC inside the Exasol Personal VM and deploy it
# to BucketFS.
#
# Why build in the VM: it is native linux/arm64 (same arch as the UDF runtime), already has
# podman + the official base image cached, and in the local edition BucketFS is a plain
# directory on that VM (/var/lib/exa/bucketfs/bfsdefault/default -> /buckets/bfsdefault/default
# inside the DB). No Docker Desktop, no 50 GB exaslct build, no BucketFS HTTP upload.
#
# Usage:  slc/build_deploy_slc.sh            # deploys python3_shield_v1
#         SLC_NAME=python3_shield_v2 slc/build_deploy_slc.sh
#         FORCE=1 slc/build_deploy_slc.sh    # overwrite an existing deployed version
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SLC_NAME="${SLC_NAME:-python3_shield_v1}"
DEPLOY_DIR="${EXASOL_DEPLOYMENT_DIR:-$HOME/.exasol/personal/deployments/default}"
BUCKET_DIR="/var/lib/exa/bucketfs/bfsdefault/default"
BUILD_DIR="/var/tmp/claims-shield-slc"
IMAGE="localhost/claims-shield-slc:${SLC_NAME}"

SSH_PORT="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['connection']['sshPort'])" "$DEPLOY_DIR/deployment.json")"
SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -i "$DEPLOY_DIR/local/node_access.pem")
vm()  { ssh "${SSH_OPTS[@]}" -p "$SSH_PORT" root@127.0.0.1 "$@"; }
vcp() { scp "${SSH_OPTS[@]}" -P "$SSH_PORT" "$@"; }

echo "==> Locating official python-3.12 SLC base image in the VM"
BASE_IMAGE="$(vm "podman images --format '{{.Repository}}:{{.Tag}}' | grep 'script-language-container:standard-EXASOL-all-python-3.12' | head -1")"
[ -n "$BASE_IMAGE" ] || { echo "Base image not found. Run: exasol slc install PYTHON3" >&2; exit 1; }
echo "    $BASE_IMAGE"

if vm "test -e $BUCKET_DIR/$SLC_NAME" && [ "${FORCE:-0}" != "1" ]; then
  echo "BucketFS already contains $SLC_NAME. Bump SLC_NAME (e.g. python3_shield_v2) or set FORCE=1." >&2
  exit 1
fi

echo "==> Copying build context to VM:$BUILD_DIR"
vm "rm -rf $BUILD_DIR && mkdir -p $BUILD_DIR"
vcp "$HERE/Containerfile" "$HERE/requirements-shield.txt" "root@127.0.0.1:$BUILD_DIR/"

echo "==> Building $IMAGE (linux/arm64, native)"
vm "cd $BUILD_DIR && podman build --build-arg BASE_IMAGE='$BASE_IMAGE' -t '$IMAGE' -f Containerfile ."

echo "==> Exporting container filesystem into BucketFS: /buckets/bfsdefault/default/$SLC_NAME"
vm "set -e
    cid=\$(podman create '$IMAGE' true)
    rm -rf '$BUCKET_DIR/.$SLC_NAME.tmp' && mkdir -p '$BUCKET_DIR/.$SLC_NAME.tmp'
    podman export \"\$cid\" | tar -x -C '$BUCKET_DIR/.$SLC_NAME.tmp'
    podman rm \"\$cid\" >/dev/null
    test -x '$BUCKET_DIR/.$SLC_NAME.tmp/exaudf/exaudfclient'
    rm -rf '$BUCKET_DIR/$SLC_NAME' && mv '$BUCKET_DIR/.$SLC_NAME.tmp' '$BUCKET_DIR/$SLC_NAME'
    mkdir -p '$BUCKET_DIR/claims_shield/models'
    du -sh '$BUCKET_DIR/$SLC_NAME'"

echo "==> Recording exact package versions -> slc/slc-freeze.txt (use these for training in Jupyter)"
vm "podman run --rm --entrypoint python3 '$IMAGE' -m pip freeze" > "$HERE/slc-freeze.txt"
grep -iE '^(numpy|pandas|scikit-learn|scipy|joblib|xgboost|xgboost-cpu|xgboost_cpu|lightgbm)==' "$HERE/slc-freeze.txt"

echo "==> Done. Next: python3 slc/activate_slc.py --slc-name $SLC_NAME"
