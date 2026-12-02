#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# ALS Cross-Platform Binary Build & Release Packager
# Usage:
#   ./build_release.sh --version v1.0.0 --app-id als-worker-prod-01 --area-id ZA-GP-PTA-01
# ---------------------------------------------------------------------------

VERSION="${VERSION:-v0.1.0}"
APP_ID="${ALS_APP_ID:-als-worker-prod-01}"
AREA_ID="${ALS_AREA_ID:-ZA-GP-PTA-01}"
LICENSE_SERVER_URL="${LICENSE_SERVER_URL:-https://als.yourdomain.example}"
ENTRYPOINT="${ENTRYPOINT:-proc.py}"
OUTPUT_ROOT="${OUTPUT_ROOT:-dist_releases}"
TARGETS="${TARGETS:-linux-x86_64}"   # Space-separated: e.g. "linux-x86_64 windows-x86_64"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version) VERSION="$2"; shift 2 ;;
    --app-id) APP_ID="$2"; shift 2 ;;
    --area-id) AREA_ID="$2"; shift 2 ;;
    --server-url) LICENSE_SERVER_URL="$2"; shift 2 ;;
    --entrypoint) ENTRYPOINT="$2"; shift 2 ;;
    --targets) TARGETS="$2"; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 1 ;;
  esac
done

if ! command -v pyinstaller >/dev/null 2>&1; then
  echo "[-] pyinstaller is not installed. Install with: pip install pyinstaller" >&2
  exit 1
fi

RELEASE_DIR="${OUTPUT_ROOT}/${APP_ID}/${VERSION}"
STAGING_DIR="${RELEASE_DIR}/staging"
mkdir -p "${STAGING_DIR}"

echo "[*] Packaging ${APP_ID} (${VERSION}) for area ${AREA_ID}..."

# 1. Generate default runtime config & zero-touch install wrapper for the binary bundle
cat > "${STAGING_DIR}/als_runtime.env" <<EOF
ALS_APP_ID=${APP_ID}
ALS_AREA_ID=${AREA_ID}
LICENSE_SERVER_URL=${LICENSE_SERVER_URL}
ALS_LOG_URL=${LICENSE_SERVER_URL}/api/v1/als/logs
EOF

cat > "${STAGING_DIR}/install_and_run.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "${SCRIPT_DIR}/als_runtime.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${SCRIPT_DIR}/als_runtime.env"
  set +a
fi

BIN_NAME="${1:-als-worker}"
shift || true

echo "[*] Running zero-touch license check for ${ALS_APP_ID} (${ALS_AREA_ID})..."
"${SCRIPT_DIR}/${BIN_NAME}" --bootstrap-only
exec "${SCRIPT_DIR}/${BIN_NAME}" "$@"
EOF
chmod +x "${STAGING_DIR}/install_and_run.sh"

# 2. Build standalone binary via PyInstaller into a target-tagged directory
for target in ${TARGETS}; do
  TARGET_BIN_DIR="${RELEASE_DIR}/${target}"
  WORK_BUILD_DIR="/tmp/pyinstaller_${APP_ID}_${target}_$$"
  mkdir -p "${TARGET_BIN_DIR}" "${WORK_BUILD_DIR}"

  BIN_BASENAME="als-worker-${target}"
  if [[ "${target}" == windows-* ]]; then
    BIN_BASENAME="als-worker-${target}.exe"
  fi

  echo "[*] Building ${BIN_BASENAME} from ${ENTRYPOINT}..."
  pyinstaller \
    --noconfirm \
    --clean \
    --onefile \
    --name "${BIN_BASENAME%.exe}" \
    --distpath "${TARGET_BIN_DIR}" \
    --workpath "${WORK_BUILD_DIR}" \
    --specpath "${WORK_BUILD_DIR}" \
    --hidden-import=als_logger \
    --hidden-import=license_bootstrap \
    --hidden-import=instance_worker \
    --hidden-import=stub \
    "${ENTRYPOINT}"

  # Copy runtime helper files alongside the compiled binary
  cp "${STAGING_DIR}/als_runtime.env" "${TARGET_BIN_DIR}/als_runtime.env"
  cp "${STAGING_DIR}/install_and_run.sh" "${TARGET_BIN_DIR}/install_and_run.sh"

  # Create versioned archive for this platform target
  ARCHIVE_NAME="${APP_ID}_${VERSION}_${target}.tar.gz"
  tar -czf "${RELEASE_DIR}/${ARCHIVE_NAME}" -C "${TARGET_BIN_DIR}" .

  rm -rf "${WORK_BUILD_DIR}"
  echo "[✓] Packaged ${RELEASE_DIR}/${ARCHIVE_NAME}"
done

# 3. Generate SHA-256 checksums and release manifest
(
  cd "${RELEASE_DIR}"
  sha256sum ./*.tar.gz > SHA256SUMS.txt
)

cat > "${RELEASE_DIR}/release_manifest.json" <<EOF
{
  "app_id": "${APP_ID}",
  "area_id": "${AREA_ID}",
  "version": "${VERSION}",
  "license_server_url": "${LICENSE_SERVER_URL}",
  "entrypoint": "${ENTRYPOINT}",
  "targets": [$(printf '"%s",' ${TARGETS} | sed 's/,$//')],
  "generated_at_utc": "$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
}
EOF

rm -rf "${STAGING_DIR}"
echo "[✓] Release complete at: ${RELEASE_DIR}"
