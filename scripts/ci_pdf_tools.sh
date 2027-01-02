#!/usr/bin/env bash
# Install the shared, signed Ubuntu PDF prerequisites for CI.
set -euo pipefail
echo 'KOTEKOMI_QPDF_EXECUTABLE=/usr/bin/qpdf' >> "$GITHUB_ENV"
apt_root="$RUNNER_TEMP/kotekomi-apt"
mkdir -p "$apt_root/sources.list.d"
cat > "$apt_root/ubuntu.sources" <<'EOF'
Types: deb
URIs: https://archive.ubuntu.com/ubuntu/
Suites: noble noble-updates noble-backports
Components: main restricted universe multiverse
By-Hash: force
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg

Types: deb
URIs: https://security.ubuntu.com/ubuntu/
Suites: noble-security
Components: main restricted universe multiverse
By-Hash: force
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
EOF
apt_options=(
  -o "Dir::Etc::sourcelist=$apt_root/ubuntu.sources"
  -o "Dir::Etc::sourceparts=$apt_root/sources.list.d"
  -o Acquire::Retries=2
  -o Acquire::http::Timeout=20
  -o Acquire::https::Timeout=20
)
# A mirror can rotate indexes between fetching InRelease and Packages.
# Retry the whole signed index refresh, not just the failed file.
for attempt in 1 2 3; do
  lists="$(mktemp -d "$apt_root/lists.XXXXXX")"
  chmod 0755 "$lists"
  mkdir -p "$lists/partial"
  list_option="-oDir::State::lists=$lists"
  if sudo apt-get "${apt_options[@]}" "$list_option" --error-on=any update; then
    break
  else
    update_status=$?
  fi
  if (( attempt == 3 )); then
    exit "$update_status"
  fi
  echo "APT index refresh failed (attempt $attempt of 3); retrying with fresh lists." >&2
  sleep "$((5 * attempt))"
done
sudo apt-get "${apt_options[@]}" "$list_option" install --yes poppler-utils qpdf
