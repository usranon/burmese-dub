#!/data/data/com.termux/files/usr/bin/bash
# Burmese Dub - Termux setup. Safe to run again.
cd "$(dirname "$0")" || exit 1
echo "== Burmese Dub setup =="

[ -d "$HOME/storage" ] || { echo "Tap ALLOW on the storage popup."; termux-setup-storage; sleep 5; }

pkg update -y
pkg install -y python ffmpeg curl git cmake clang make unzip || { echo "pkg install failed"; exit 1; }
pkg install -y espeak 2>/dev/null || true

# Python packages. Force pure-Python builds so nothing needs a compiler/Rust on Android.
export MULTIDICT_NO_EXTENSIONS=1 YARL_NO_EXTENSIONS=1 FROZENLIST_NO_EXTENSIONS=1 \
       AIOHTTP_NO_EXTENSIONS=1 PROPCACHE_NO_EXTENSIONS=1
pip install -r requirements.txt || echo "pip install failed - see the troubleshooting list"

# whisper.cpp: prebuilt Termux package if there is one, otherwise build it.
have_whisper() { command -v whisper-cli >/dev/null 2>&1 || [ -x "$HOME/whisper.cpp/build/bin/whisper-cli" ]; }
have_whisper || pkg install -y whisper-cpp 2>/dev/null
if ! have_whisper; then
  echo "Building whisper.cpp (5-15 minutes, keep the screen on) ..."
  [ -d "$HOME/whisper.cpp" ] || git clone --depth 1 https://github.com/ggml-org/whisper.cpp "$HOME/whisper.cpp"
  cd "$HOME/whisper.cpp" || exit 1
  build() { cmake -B build -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF "$@" && \
            cmake --build build -j2 --config Release; }
  build || { rm -rf build; echo "Retrying without CPU-specific optimisations ..."; build -DGGML_NATIVE=OFF; }
  cd - >/dev/null
fi
have_whisper && echo "whisper.cpp: OK" || echo "whisper.cpp: FAILED (see the troubleshooting list)"

# Let the Burmese Dub Android app start this tool inside Termux.
mkdir -p "$HOME/.termux"
grep -qs "^allow-external-apps" "$HOME/.termux/termux.properties" || echo "allow-external-apps=true" >> "$HOME/.termux/termux.properties"
termux-reload-settings 2>/dev/null || true

python3 dub.py selftest quick | tail -n 3
echo
echo "Done."
echo "  App (screen):   cd ~/burmese-dub && python bd_server.py     then open http://127.0.0.1:8765"
echo "  Terminal menu:  cd ~/burmese-dub && python dub.py"
