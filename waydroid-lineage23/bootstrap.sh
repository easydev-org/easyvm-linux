#!/bin/sh
# easyvm bootstrap for debian-waydroid - SELF-CONTAINED: no arguments, everything built in.
#
# = WHAT THIS LEG IS ===================================================================
#
# A Debian 13 guest whose screen IS the Android UI: waydroid (Android in a container on the kernel)
# inside cage (a single-app Wayland kiosk). The BASE IMAGE (`base-debian-waydroid`) already carries the
# GENERIC kernel (which has the binder module), waydroid and cage, and the cage systemd unit. So this
# bootstrap only does what every easyvm guest needs, plus `waydroid init`:
#
#   the account + its password, hostname/zone/locale, DNS, the guest agent -connect, and `waydroid init`
#   (which downloads the ~1 GiB system+vendor image; the bridge provides the network).
#
# = IT RUNS AS ROOT, ONCE, AT BOOT =====================================================
#
# `tools/disk-config.py` writes a boot oneshot into the disk; that oneshot fetches THIS file from the
# daemon's share and runs it as root, once. Everything here is a read-back, not an exit status.

set -eu

PASSWORD="vmpass"
TARGET_USER="vmuser"
TARGET_HOST="easyvm-waydroid"
AGENT_URL="http://172.30.0.1:8080/shared/easyvm-agent"
AGENT_HOST="172.30.0.1:47590"
DNS="172.30.0.1"

# = WHICH ANDROID IMAGE THIS LEG USES ==================================================
# The base image (kernel+binder+cage) is identical for every waydroid leg; only the Android
# system/vendor image differs. WAYDROID_INIT selects how it is obtained:
#   * "official"  -> plain `waydroid init` (downloads LineageOS 20 / Android 13 from ota.waydro.id)
#   * "custom"    -> download WAYDROID_SYSTEM_URL [+ WAYDROID_VENDOR_URL] (.zip), extract system.img and
#                    vendor.img, drop them in /etc/waydroid-extra/images/, then `waydroid init -f`.
# For a single-bundle build (Lineage 21/22) both imgs are in WAYDROID_SYSTEM_URL; leave VENDOR empty.
WAYDROID_INIT="custom"
WAYDROID_SYSTEM_URL="https://github.com/WayDroid-ATV/waydroid-builds/releases/download/20260717/lineage-23.2-20260717-VANILLA-waydroid_x86_64-system.zip"
WAYDROID_VENDOR_URL="https://github.com/WayDroid-ATV/waydroid-builds/releases/download/20260717/lineage-23.2-20260717-MAINLINE-waydroid_x86_64-vendor.zip"

say() { echo "easyvm-seed: $*"; }

# = DNS FIRST, BEFORE ANYTHING RESOLVES A NAME ==========================================
# resolved is not always running this early; write a real resolv.conf (the bridge resolver) so apt and
# `waydroid init` can reach the network. The base image has no systemd-resolved dependency here.
mkdir -p /etc
printf 'nameserver %s\nnameserver 1.1.1.1\n' "$DNS" > /etc/resolv.conf
say "dns: $(head -1 /etc/resolv.conf)"

# = THE SCREEN + TTY STAYS USABLE =======================================================
set -e

# = THE ACCOUNT =========================================================================
if ! id "$TARGET_USER" >/dev/null 2>&1; then
    useradd -m -s /bin/bash "$TARGET_USER" || true
    say "created $TARGET_USER"
fi
echo "$TARGET_USER:$PASSWORD" | chpasswd || true
# the hash is what actually authenticates; verify it is set and not empty/NP
if grep -qE "^${TARGET_USER}:[*!]" /etc/shadow; then
    say "WARNING: password for $TARGET_USER looks unset in /etc/shadow"
fi
# SUDO, AS A FILE, so the account is the human one (waydroid/cage run as root via systemd).
printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$TARGET_USER" > /etc/sudoers.d/10-easyvm
chmod 0440 /etc/sudoers.d/10-easyvm
say "account $TARGET_USER ready"

# = NAME, ZONE, LOCALE =================================================================
echo "$TARGET_HOST" > /etc/hostname
hostname "$TARGET_HOST" 2>/dev/null || true
if ! grep -q "$TARGET_HOST" /etc/hosts; then
    printf '127.0.1.1\t%s\n' "$TARGET_HOST" >> /etc/hosts
fi
ln -sf /usr/share/zoneinfo/UTC /etc/localtime 2>/dev/null || true
echo UTC > /etc/timezone 2>/dev/null || true
if [ -f /etc/locale.gen ]; then
    if ! grep -qE '^en_US.UTF-8 UTF-8' /etc/locale.gen; then
        sed -i 's/^# *en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/' /etc/locale.gen || true
    fi
    locale-gen >/dev/null 2>&1 || true
fi
say "name/zone/locale set: $(hostname 2>/dev/null || echo "$TARGET_HOST")"

# = THE GUEST AGENT, OVER THE NAT-ONLY REVERSE CHANNEL ==================================
AGENT_BIN=/usr/local/bin/easyvm-agent
mkdir -p /usr/local/bin
if [ -n "$AGENT_URL" ]; then
    if curl -fsS -o "$AGENT_BIN" "$AGENT_URL" 2>/dev/null || wget -qO "$AGENT_BIN" "$AGENT_URL" 2>/dev/null; then
        chmod 0755 "$AGENT_BIN"
        cat > /etc/systemd/system/easyvm-agent.service <<UNIT
[Unit]
Description=easyvm-agent - reverse control channel (dials the host at boot)
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
ExecStart=${AGENT_BIN} -connect ${AGENT_HOST}
Restart=always
RestartSec=2
[Install]
WantedBy=multi-user.target
UNIT
        systemctl daemon-reload >/dev/null 2>&1 || true
        systemctl enable --now easyvm-agent.service >/dev/null 2>&1 || true
        say "guest agent -> ${AGENT_HOST}"
    else
        say "WARNING: could not fetch easyvm-agent from $AGENT_URL"
    fi
fi

# = BINDER + WAYDROID ==================================================================
# The base image already installed waydroid, cage, the generic kernel (binder module) and the cage
# systemd unit. Here: load binder with the device names Android wants, init waydroid (downloads the
# ~1 GiB image), and (re)start the container. The cage unit is enabled in the base image and runs on
# tty1; it takes over once waydroid-container is up.
if command -v modprobe >/dev/null 2>&1; then
    modprobe binder_linux devices=binder,hwbinder,vndbinder 2>/dev/null || true
fi
say "binder: $(lsmod 2>/dev/null | grep -c binder_linux) loaded; device: $(ls /dev/binder* 2>/dev/null | tr '\n' ' ')"

if command -v waydroid >/dev/null 2>&1; then
    if [ ! -f /var/lib/waydroid/waydroid.cfg ]; then
        systemctl enable --now waydroid-container.service >/dev/null 2>&1 || true
        if [ "$WAYDROID_INIT" = "custom" ] && [ -n "$WAYDROID_SYSTEM_URL" ]; then
            # = A COMMUNITY (WayDroid-ATV) IMAGE: download the zip(s), extract system.img + vendor.img
            # into /etc/waydroid-extra/images/, then `waydroid init -f` uses THOSE instead of the OTA.
            # (21/22 ship ONE zip with both imgs; 23/24 ship separate system + vendor zips.)
            #
            # ON THE ROOT FILESYSTEM, NOT /tmp: the unpacked system.img alone is ~4 GiB and vendor ~2 GiB,
            # and /tmp is a tmpfs of about half the VM's RAM (3 GiB) - it CANNOT hold them (MEASURED: the
            # first attempt stayed uninitialized because the extraction had nowhere to go). /var/tmp is
            # on the 16 GiB disk this leg boots. The zips are removed after extraction to free space.
            WD=/var/tmp/wdimg
            say "custom image: downloading $WAYDROID_SYSTEM_URL (to $WD on the root fs)"
            rm -rf "$WD"; mkdir -p /etc/waydroid-extra/images "$WD"
            ok=1
            for u in "$WAYDROID_SYSTEM_URL" ${WAYDROID_VENDOR_URL:+"$WAYDROID_VENDOR_URL"}; do
                f="$WD/$(basename "$u")"
                say "  fetch $(basename "$u")"
                curl -fL --retry 3 --retry-delay 5 -o "$f" "$u" 2>>/var/log/easyvm-bootstrap.log \
                    || { say "  DOWNLOAD FAILED: $u"; ok=0; }
            done
            if [ "$ok" = 1 ]; then
                say "  extracting (to $WD/x)"
                mkdir -p "$WD/x"
                for z in "$WD"/*.zip; do
                    unzip -o "$z" -d "$WD/x" >/dev/null 2>&1 || say "  unzip failed: $z"
                done
                rm -f "$WD"/*.zip   # free the zips before copying the (larger) imgs
                # find the two imgs ANYWHERE under the extraction (layout differs per release).
                si=$(find "$WD/x" -name 'system.img' -type f 2>/dev/null | head -1)
                vi=$(find "$WD/x" -name 'vendor.img' -type f 2>/dev/null | head -1)
                if [ -n "$si" ] && [ -n "$vi" ]; then
                    cp "$si" /etc/waydroid-extra/images/system.img
                    cp "$vi" /etc/waydroid-extra/images/vendor.img
                    say "  images in place: system=$(stat -c%s /etc/waydroid-extra/images/system.img) vendor=$(stat -c%s /etc/waydroid-extra/images/vendor.img)"
                    rm -rf "$WD"
                    waydroid init -f 2>&1 | sed 's/^/  waydroid| /' || say "WARNING: waydroid init -f failed"
                else
                    say "  COULD NOT FIND system.img/vendor.img in the extracted zips (system=$si vendor=$vi)"
                fi
            fi
        else
            say "waydroid init (official LineageOS 20 / Android 13; downloads ~1 GiB)"
            waydroid init 2>&1 | sed 's/^/  waydroid| /' || say "WARNING: waydroid init failed (see above)"
        fi
    else
        say "waydroid already initialized"
    fi
    # = FORCE SOFTWARE RENDERING: THE ONLY PATH THAT WORKS IN THIS GPU-LESS VM ============
    # THIS IS THE BLACK-SCREEN FIX (MEASURED + the waydroid docs' "Get Waydroid to work through a VM"
    # and ArchWiki "Software rendering"). In a VM with no real GPU, waydroid defaults to
    # ro.hardware.gralloc=minigbm_gbm_mesa + ro.hardware.egl=mesa. Its HWComposer then tries to hand a
    # gbm/dmabuf buffer to the compositor through Mesa EGL, and with no usable GPU that path aborts
    # (MEASURED: surfaceflinger SIGABRT in a restart loop, `restarting` forever, DRM frame pure black
    # while `waydroid status` said RUNNING). Setting gralloc=default + egl=swiftshader makes Android
    # composite on the CPU (SwiftShader) into shm buffers the pixman cage CAN display.
    #
    # ORDER MATTERS: `waydroid upgrade -o` REGENERATES waydroid_base.prop AND the lxc config from
    # waydroid.cfg, so it runs BEFORE the lxc patch below (otherwise it would undo it). It reads the
    # [properties] section, applies it last, and survives future `waydroid init`/`upgrade`.
    CFGP=/var/lib/waydroid/waydroid.cfg
    if [ -f "$CFGP" ]; then
        say "forcing software rendering (gralloc=default egl=swiftshader gralloc.gbm.legacy=true)"
        grep -q '^\[properties\]' "$CFGP" || printf '\n[properties]\n' >> "$CFGP"
        for kv in "ro.hardware.gralloc=default" "ro.hardware.egl=swiftshader" "ro.hardware.vulkan=default" "gralloc.gbm.legacy=true"; do
            k="${kv%%=*}"
            if grep -q "^${k}=" "$CFGP"; then
                sed -i "s#^${k}=.*#${kv}#" "$CFGP"
            else
                # no active line: strip a commented one if present, then add under [properties]
                sed -i "/^#\s*${k}=/d" "$CFGP" 2>/dev/null || true
                sed -i "/^\[properties\]/a ${kv}" "$CFGP"
            fi
        done
        say "waydroid.cfg props: $(grep -E '^(ro\.hardware\.(gralloc|egl|vulkan)|gralloc\.gbm\.legacy)=' "$CFGP" | tr '\n' ' ')"
    fi
    # APPLY it now: stop the container so the upgrade is clean, run `upgrade -o` (offline), which
    # rewrites waydroid_base.prop + the lxc config from the cfg above. The container starts after the
    # lxc patch below.
    systemctl stop waydroid-container.service >/dev/null 2>&1 || true
    if command -v waydroid >/dev/null 2>&1; then
        waydroid upgrade -o >/dev/null 2>&1 || say "WARNING: waydroid upgrade -o failed (props may not apply)"
        # RE-ASSERT THE PROPS DIRECTLY into waydroid_base.prop. On the COMMUNITY (WayDroid-ATV lineage
        # 21+) images `upgrade -o` did NOT carry the cfg [properties] into base.prop - MEASURED: the
        # running Android 14 still reported gralloc=minigbm_generic / egl=angle and hwcomposer crash-
        # looped (black screen), while the official lineage-20 image DID apply them. Writing the three
        # lines here guarantees they are present for every version (each replace-or-append).
        BP=/var/lib/waydroid/waydroid_base.prop
        if [ ! -f "$BP" ]; then : > "$BP"; fi
        for kv in "ro.hardware.gralloc=default" "ro.hardware.egl=swiftshader" "ro.hardware.vulkan=default" "gralloc.gbm.legacy=true"; do
            k="${kv%%=*}"
            if grep -q "^${k}=" "$BP"; then
                sed -i "s#^${k}=.*#${kv}#" "$BP"
            else
                echo "$kv" >> "$BP"
            fi
        done
        say "waydroid_base.prop props: $(grep -E '^(ro\.hardware\.(gralloc|egl|vulkan)|gralloc\.gbm\.legacy)=' "$BP" | tr '\n' ' ')"
    fi
    # = PATCH THE WAYDROID LXC CONFIG FOR A VM WITH CGROUP v2 / APPARMOR ==============
    # MEASURED on CI: `waydroid init` succeeds but the LXC container fails to start. The generated
    # /var/lib/waydroid/lxc/waydroid/config has three things that break on Debian 13 / a VM:
    #   * lxc.hook.post-stop = /dev/null   -> lxc tries to EXEC /dev/null: "Permission denied" 126
    #   * lxc.apparmor.profile = lxc-waydroid -> the profile denies mounts in this kernel
    #   * lxc.mount.auto = cgroup:ro ...   -> cgroup v2 mounted ro breaks lxc-start on cgroup v2
    # Fix them in place (idempotent) so the container can start:
    CFG=/var/lib/waydroid/lxc/waydroid/config
    if [ -f "$CFG" ]; then
        sed -i '/^lxc\.hook\.post-stop/d' "$CFG" 2>/dev/null || true
        sed -i 's/^lxc\.apparmor\.profile.*/lxc.apparmor.profile = unconfined/' "$CFG" 2>/dev/null || true
        sed -i 's/^lxc\.mount\.auto.*/lxc.mount.auto = proc:mixed sys:mixed cgroup:rw:force/' "$CFG" 2>/dev/null || true
        # = THE PULSE SOCKET BIND BREAKS THE CONTAINER (MEASURED) ====================
        # config_session binds /run/cage/pulse/native (PulseAudio) into the rootfs, but this guest has no
        # PulseAudio, so the source does not exist and lxc-start dies with:
        #   Failed to mount "/run/cage/pulse/native" ... No such file or directory
        #   Failed to setup mount entries / Failed to setup container "waydroid"
        # Drop every pulse/xdg bind (there is no audio session to share) in config_session AND
        # config_nodes.
        for sub in "$CFG" /var/lib/waydroid/lxc/waydroid/config_session \
                   /var/lib/waydroid/lxc/waydroid/config_nodes; do
            [ -f "$sub" ] || continue
            sed -i '/pulse/d' "$sub" 2>/dev/null || true
            sed -i '/run\/xdg/d' "$sub" 2>/dev/null || true
        done
        say "patched waydroid lxc config (hook/apparmor/cgroup/pulse)"
    fi
    systemctl enable --now waydroid-container.service >/dev/null 2>&1 || true
    # THE PULSE SOCKET THE CONTAINER BINDS MUST EXIST (see the cage unit): waydroid's config_session
    # binds $XDG_RUNTIME_DIR/pulse/native and lxc-start fails if the source is missing. Make the path
    # exist and point the session's runtime dir at the same one cage uses.
    mkdir -p /run/cage/pulse 2>/dev/null && touch /run/cage/pulse/native 2>/dev/null && \
        chmod 0666 /run/cage/pulse/native 2>/dev/null || true
    # DO NOT START THE SESSION HERE. cage-waydroid.service is the ONE owner of the Android session:
    # it runs `dbus-run-session -- cage -- waydroid show-full-ui`, and cage provides the Wayland seat
    # (wayland-0). A session started HERE (outside cage) has NO valid Wayland output, so its
    # SurfaceFlinger SIGABRTs in a restart loop, and cage's later show-full-ui finds a session already
    # running and exits - the two fight (MEASURED: cage restart counter climbing, SurfaceFlinger
    # 'restarting', the DRM frame pure black while `waydroid status` still said RUNNING). So leave the
    # session entirely to cage; just make sure the container is up for it to attach to.
    say "leaving the waydroid session to cage (single owner; no session started here)"
    say "waydroid status: $(waydroid status 2>&1 | tr '\n' ' ' | cut -c1-160)"
fi

# = THE MARKER =========================================================================
# Written LAST, only after every required phase: the stage reads `READY <user> <host>` over the agent.
printf 'READY %s %s\n' "$TARGET_USER" "$TARGET_HOST" > /run/easyvm-seed-done
say "READY"
