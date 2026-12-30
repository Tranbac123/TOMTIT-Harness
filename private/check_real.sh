# One synthetic task with the real model inside the built image. The key is only passed at run time.
# Usage: check_real.sh <image name> <env file with VNPTAI_API_KEY, VNPTAI_BASE_URL and VNPTAI_MODELS>
# The limits are those of the shared team key of Round 1. Do not run it next to a benchmark with the same key.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
docker run -i --rm --platform linux/amd64 --read-only --user 65534:65534 --tmpfs /tmp:size=1g --tmpfs /work:size=1g \
 --tmpfs /app:mode=1777 --tmpfs /logs:mode=1777 -e HOME=/work --cap-drop ALL --security-opt no-new-privileges --memory 4g --cpus 2 \
 -e LITELLM_LOCAL_MODEL_COST_MAP=True -e TOMTIT_TPM=61000 -e TOMTIT_RPM=18 --env-file "$2" \
 --entrypoint python "$1" - < "$here/../tests/container_real.py"
