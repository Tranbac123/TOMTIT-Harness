# Builds the Round 2 files in an empty folder: code.zip, image.tar.gz and their checksums.
# Usage: build.sh <empty output folder> [image name] [report.pdf]
# The report holds personal data, so it is not in the repository. Without it the result is only a draft.
set -eu
here=$(cd "$(dirname "$0")" && pwd); out=${1:?output folder}; image=${2:-tomtit-harness:v1}
mkdir -p "$out"; [ -z "$(ls -A "$out")" ] || { echo "$out is not empty"; exit 1; }
src=$out/src; mkdir "$src"
# Only committed files, so no key, log or cache can slip in.
git -C "$here/.." archive HEAD kit/tomtit | tar x --strip-components=1 -C "$src"
git -C "$here/.." archive HEAD private | tar x --strip-components=1 -C "$src"
rm "$src"/*.sh
if [ -n "${3:-}" ]; then
  [ "$(head -c 5 "$3")" = "%PDF-" ] || { echo "$3 is not a PDF"; exit 1; }
  cp "$3" "$src/bao_cao_ky_thuat.pdf"
fi
chmod -R a+rX "$src"
docker build --platform linux/amd64 -t "$image" "$src"
(cd "$src" && COPYFILE_DISABLE=1 zip -qrX ../code.zip .)
docker save "$image" | gzip > "$out/image.tar.gz"
(cd "$out" && shasum -a 256 code.zip image.tar.gz | tee SHA256SUMS && ls -l code.zip image.tar.gz)
