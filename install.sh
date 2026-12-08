#!/data/data/com.termux/files/usr/bin/bash
# Burmese Dub - one-line installer for Termux.
#   curl -fsSL https://raw.githubusercontent.com/usranon/burmese-dub/main/install.sh | bash
# Run it again any time to update.
REPO="https://github.com/usranon/burmese-dub.git"
DIR="$HOME/burmese-dub"
echo "== Burmese Dub installer =="
if [ ! -d "$HOME/storage" ]; then
  echo "Allow storage access when Android asks ..."
  termux-setup-storage; sleep 6
fi
pkg update -y
pkg install -y git python ffmpeg curl || { echo "pkg install failed"; exit 1; }
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" pull --ff-only || { echo "update failed"; exit 1; }
else
  git clone "$REPO" "$DIR" || { echo "download failed - is the repository public?"; exit 1; }
fi
cd "$DIR" && bash setup.sh
