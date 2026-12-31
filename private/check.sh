# Checks the built files the way the organizer runs them. Usage: check.sh <output folder of build.sh> [image name]
set -eu
here=$(cd "$(dirname "$0")" && pwd); out=${1:?output folder}; image=${2:-tomtit-harness:v1}
limits="--rm --platform linux/amd64 --network none --read-only --user 65534:65534 --tmpfs /tmp:size=1g
 --tmpfs /work:size=1g -e HOME=/work --cap-drop ALL --security-opt no-new-privileges --memory 4g --cpus 2
 -e LITELLM_LOCAL_MODEL_COST_MAP=True"
(cd "$out" && shasum -a 256 -c SHA256SUMS)
docker run $limits --entrypoint python "$image" -c "
import importlib, importlib.metadata, platform
from harbor.agents.base import BaseAgent
m, c = 'tomtit.agent:TomtitAgent'.split(':')
cls = getattr(importlib.import_module(m), c)
assert issubclass(cls, BaseAgent)
print('OK', platform.python_version(), 'harbor', importlib.metadata.version('harbor'))"
docker image inspect -f '{{.Architecture}} {{.Config.WorkingDir}} volumes={{len .Config.Volumes}}' "$image"
# One complete task with a local model server.
docker run -i $limits --tmpfs /app:mode=1777 --tmpfs /logs:mode=1777 --entrypoint python "$image" - < "$here/../tests/container_smoke.py"
# The harness in the image equals the one in code.zip.
rm -rf "$out/compare" && mkdir "$out/compare" && unzip -q "$out/code.zip" -d "$out/compare/zip"
id=$(docker create --platform linux/amd64 "$image" x) && docker cp -q "$id:/harness/tomtit" "$out/compare/image" && docker rm "$id" > /dev/null
diff -r "$out/compare/zip/tomtit" "$out/compare/image" && echo "code.zip = image"
[ "$(tar tzf "$out/image.tar.gz" | grep -c manifest.json)" = 1 ] && echo "one image archive"
ls "$out/compare/zip"; [ -f "$out/compare/zip/bao_cao_ky_thuat.pdf" ] || echo "MISSING: bao_cao_ky_thuat.pdf"
