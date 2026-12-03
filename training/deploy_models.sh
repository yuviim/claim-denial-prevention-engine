#!/usr/bin/env bash
# Claims Shield — copy a trained model version into BucketFS.
#
# Local Exasol Personal has no BucketFS HTTP endpoint: BucketFS is a directory on the launcher's host share
# (<deployment>/local/runtime/vm-shared/exa/bucketfs/bfsdefault/default) that the DB mounts at /buckets/bfsdefault/default.
# Files are written to a temp dir and swapped in atomically, so UDFs never see a half-copied model.
#
# Usage: training/deploy_models.sh v1          (FORCE=1 to overwrite an existing version)
#        PROMOTE=1 training/deploy_models.sh v1  also point claims_shield/models/CURRENT at v1
#        PROMOTE_ONLY=1 training/deploy_models.sh v1   just switch CURRENT (instant rollback/roll-forward)
#
# UDFs resolve their model directory from models/CURRENT when a UDF VM starts, so promoting
# a version takes effect for new queries without touching any SQL.
set -euo pipefail
VERSION="${1:?usage: deploy_models.sh <model_version>}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/models/$VERSION"
# Exasol Personal 2.5: no SSH key; BucketFS is a folder on the host share (the DB sees it as /buckets/bfsdefault/default)
DEPLOY_DIR="${EXASOL_DEPLOYMENT_DIR:-$(exakit info --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["runtime"]["deployment_dir"])')}"
BFS="$DEPLOY_DIR/local/runtime/vm-shared/exa/bucketfs/bfsdefault/default"
mkdir -p "$BFS"
DEST="$BFS/claims_shield/models/$VERSION"
CURRENT="$BFS/claims_shield/models/CURRENT"
vm() { bash -c "$*"; }
promote() {
  vm "test -f '$DEST/manifest.json'" || { echo "models/$VERSION is not deployed" >&2; exit 1; }
  vm "printf '%s\n' '$VERSION' > '$CURRENT.tmp' && chmod 644 '$CURRENT.tmp' && mv '$CURRENT.tmp' '$CURRENT'"
  echo "CURRENT -> $VERSION"
}
if [ "${PROMOTE_ONLY:-0}" = "1" ]; then promote; exit 0; fi
[ -f "$SRC/manifest.json" ] || { echo "No trained model at $SRC (run the training notebook first)" >&2; exit 1; }

if vm "test -e '$DEST'" && [ "${FORCE:-0}" != "1" ]; then
  echo "BucketFS already has models/$VERSION - bump the version or set FORCE=1" >&2
  exit 1
fi

vm "rm -rf '$DEST.tmp' && mkdir -p '$DEST.tmp'"
find "$SRC" -maxdepth 1 -type f ! -name ".*" -exec cp {} "$DEST.tmp/" \;
vm "cd '$DEST.tmp' && chmod 644 * && rm -rf '$DEST' && mv '$DEST.tmp' '$DEST' && ls -la '$DEST'"
echo "Deployed models/$VERSION -> /buckets/bfsdefault/default/claims_shield/models/$VERSION"
[ "${PROMOTE:-0}" = "1" ] && promote
exit 0
