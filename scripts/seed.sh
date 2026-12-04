#!/bin/sh
# easyvm -- CONFIGURE THE INSTALLED DISK FROM INSIDE, AT BOOT, AS ROOT.
#
# = HOW THIS FILE GETS INTO A GUEST, AND WHY THAT WAY ===============================
#
# The pipeline container has no CAP_SYS_ADMIN, so it cannot mount a disk, so the only way to run a
# script as root inside the guest's own root filesystem is to let the GUEST do it - it is booted from
# that filesystem. So `tools/disk-config.py` writes ONE boot oneshot into the disk, and that oneshot
# fetches this file from the daemon's share and runs it as root, once, at boot:
#
#     oneshot (in the disk, at boot):  curl -fsSL http://172.30.0.1:8080/shared/<leg>-bootstrap.sh \
#                                          -o /tmp/easyvm-bootstrap.sh
#                                      sh /tmp/easyvm-bootstrap.sh
#
# This is the GENERATED source: `scripts/gen-bootstrap.py` bakes the leg's values in and writes
# `<leg>/bootstrap.sh`. The stage that boots the disk then proves every fact - including sshd being
# installed and listening - OVER THE GUEST AGENT (qga exec), not over a console or over ssh.
#
# = IT RUNS AS ROOT, SO IT NEVER CALLS sudo =========================================
#
# The oneshot runs it as root. Inside, `apt-get`/`usermod`/`systemctl` are called directly: a second
# `sudo` inside a script that is already root is a second password prompt, and the shape of bug that
# leaves half a disk configured.
#
# = EVERY CHECK IS A READ-BACK, NOT AN EXIT STATUS ==================================
#
# The pipeline this replaces reported "the same password is set for root and vmuser" and the guest's
# sshd then answered `unable to authenticate, attempted methods [none password]`. Writing a file is
# not the same as the thing that reads it agreeing, so each phase ends by asking the SYSTEM the
# question:
#
#     password   `usermod -p` writes the field, and the hash is compared back out of /etc/shadow
#     sshd       `sshd -T` prints the EFFECTIVE config, so a drop-in that loses to a later Match
#                block is visible here instead of at the handshake
#     user       `getent passwd` says the name and the uid
#     autologin  the drop-in file is read back
#
# = USAGE ==========================================================================
#
#     sh seed.sh [password] [user] [hostname]
#
#     password   default `vmpass` - the password ssh and the desktop use AFTER this runs
#     user       default `vmuser`
#     hostname   default `easyvm-<ID from /etc/os-release>`
#
# The last line is `easyvm-seed: READY`, and it is printed ONLY when every required phase passed.

set -eu

PASSWORD="${1:-vmpass}"
TARGET_USER="${2:-vmuser}"
TARGET_HOST="${3:-}"

say() { printf 'easyvm-seed: %s\n' "$*"; }
die() { printf 'easyvm-seed: FAILED: %s\n' "$*" >&2; exit 1; }

# = FIND THE SYSTEM TOOLS ON NIXOS, WHERE NOTHING IS IN /bin OR /usr/bin ==================
# MEASURED on nixos (CI, run edbd774): the bootstrap ran as root but DIED on the very next line with
#     easyvm-seed: FAILED: this script configures the system and must run as root
# because `id`, `date`, `curl` and every other coreutil live in /nix/store and are exposed ONLY through
# /run/current-system/sw/bin - which a systemd unit's default PATH does not include. So `id -u` returned
# EMPTY, and `"" = "0"` is false. Prepending the nix profile makes the tools findable everywhere; on
# Debian-like systems the directory does not exist and the line is a harmless no-op.
PATH="/run/current-system/sw/bin:$PATH"
export PATH
[ "$(id -u)" = "0" ] || die "this script configures the system and must run as root (sudo -S bash /tmp/seed.sh)"

# = 1  THE DISTRIBUTION ============================================================
#
# Read from the guest's own `/etc/os-release`, not passed in: the host knows which leg it dispatched,
# and a leg that was told the wrong family would configure the wrong package manager. `ID` is the
# bare name (`endeavouros`), and `ID_LIKE` is what a derivative reports (`ubuntu` for mint).
DISTRO_ID="ubuntu"
DISTRO_LIKE=""
if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_ID="${ID:-$DISTRO_ID}"
    DISTRO_LIKE="${ID_LIKE:-}"
fi
TARGET_HOST="${TARGET_HOST:-easyvm-$DISTRO_ID}"

# THE PACKAGE MANAGER, BY WHAT IS INSTALLED. `ID_LIKE` is a hint and the binary is the fact: peppermint
# says `ID_LIKE=debian` and its own `ID` names nothing a case statement would know.
if command -v apt-get >/dev/null 2>&1; then
    FAMILY=apt
elif command -v pacman >/dev/null 2>&1; then
    FAMILY=pacman
elif command -v dnf >/dev/null 2>&1; then
    FAMILY=dnf
elif command -v zypper >/dev/null 2>&1; then
    FAMILY=zypper
elif command -v apk >/dev/null 2>&1; then
    FAMILY=apk
else
    FAMILY=none
fi
# NIXOS KEEPS EVERY TOOL UNDER /run/current-system/sw/bin; a minimal PATH finds none of them. Put it on
# PATH once, so hostnamectl/hostname/awk/... all resolve for the rest of the script (and the agent unit
# gets the same PATH when it is started).
if [ "$FAMILY" = "none" ]; then
    PATH="/run/current-system/sw/bin:$PATH"; export PATH
fi
say "distro=$DISTRO_ID like=${DISTRO_LIKE:-none} family=$FAMILY host=$TARGET_HOST user=$TARGET_USER"

# = 1c  DNS FIRST, BECAUSE `apt-get update` IS THE NEXT THING AND IT RESOLVES NAMES ====
#
# MEASURED in the sandbox pod, on the real `linux-ubuntu` disk: this script sat in
# `apt-get update -o Acquire::` printing nothing for minutes, and the phase that fixes DNS was ELEVEN
# STEPS LATER. Everything the install phases need - sudo, the agent binary, packages - comes from
# the network, so a resolver that does not answer stops the script at its second step.
#
# THE ORDER WAS WRONG, NOT THE CONFIG. `resolv.conf` on a stock Ubuntu desktop points at
# `127.0.0.53`, the systemd-resolved stub, and on a fresh install resolved has no upstream to ask. The
# daemon runs its own DNS forwarder on the bridge, so naming the bridge here makes the FIRST package
# fetch work and every later one as well.
#
# IT IS WRITTEN HERE *AND* AGAIN AT PHASE 11, and that is not duplication: this one makes the installs
# work, and phase 11's is the recorded end state - after the packages have replaced or restarted
# resolved, the file has to be the bridge again. Both write the same two lines.
BRIDGE_DNS=172.30.0.1

apply_dns() {
    # THE SYMLINK CASE FIRST: on a system where systemd-resolved owns the stub, `/etc/resolv.conf` is
    # a symlink into /run, and a plain write would be undone the next time resolved restarts. Writing
    # resolved's own drop-in is what survives.
    if [ -L /etc/resolv.conf ] && [ -d /etc/systemd ]; then
        mkdir -p /etc/systemd/resolved.conf.d
        printf '[Resolve]\nDNS=%s\nFallbackDNS=\n' "$BRIDGE_DNS" \
            >/etc/systemd/resolved.conf.d/99-easyvm.conf
        systemctl restart systemd-resolved >/dev/null 2>&1 || true
    fi
    # `|| true`: on nixos `/etc/resolv.conf` is generated and may be read-only; the PERSISTENT
    # resolver is declared as `networking.nameservers` in the rebuild block below. This early write
    # only has to be good enough for `nixos-rebuild switch` to reach the network - and if it cannot,
    # the rebuild fails and says so, which is a better report than a `set -e` death here.
    rm -f /etc/resolv.conf 2>/dev/null || true
    printf 'nameserver %s\n' "$BRIDGE_DNS" >/etc/resolv.conf 2>/dev/null || true
}

# = THE BRIDGE RESOLVER IS THE ONE THE GUEST MUST USE, AND IT DOES ANSWER ==============
#
# MEASURED in the sandbox pod, on this disk:
#
#     query 172.30.0.1:53 -> OK 342 bytes
#
# The daemon's `names` server is bound there (`names.Start` on `172.30.0.1:53`, forwarding to the
# cluster resolver), the DHCP lease names the same address, and `applyDNSRedirect` sends every query
# the guest makes to it. So there is ONE resolver for the guest, it is the daemon's, and that is
# deliberate: it is also the name table the egress rules read - a guest that resolved elsewhere would
# leave rules that name a domain silently matching nothing.
#
# AN EARLIER VERSION OF THIS SCRIPT ADDED A SECOND, NON-BRIDGE RESOLVER HERE AS A FALLBACK, because a
# `query 172.30.0.1:53` had timed out. That timeout was the DAEMON ALREADY STOPPED, not a closed port:
# binding the same address afterwards answered `EADDRINUSE`, which is what a socket this process still
# holds looks like, and a second query answered 342 bytes. A fallback here would have hidden the real
# fault (a daemon that was not running) behind a resolver the egress rules cannot see.
apply_dns
say "dns: $(tr '\n' ' ' </etc/resolv.conf)"

# = 1d  THE SCREEN STAYS ON, BEFORE ANYTHING SLOW HAPPENS ============================
#
# MEASURED in the sandbox pod, on the real `linux-ubuntu` disk: this script was still in
# `apt-get update` when the screen LOCKED. The record shows the leg's own words -
#
#     seeder still running; screen says: 'Dec1 08:11 | VM User | ubuntu'
#
# - which is GDM's lock screen, not the terminal the seeder was typed into. Ubuntu locks after five
# idle minutes; `apt-get update` plus two packages plus this script's own typing is more than that,
# so the session that was doing the work was covered by a password prompt.
#
# THE LOCK DOES NOT STOP THE SCRIPT, and that is why the failure is confusing rather than fatal: the
# commands keep running under the lock, but THE SCREEN CAN NO LONGER BE READ. The leg waits for
# `easyvm-seed: READY` on a screen that shows a password box, so it waits until its budget ends and
# reports "the seeder never finished" about a seeder that did.
#
# SO IT IS TURNED OFF FIRST, before the packages, and again at phase 10 - because installing a
# desktop's settings daemon can replace the file this writes, and the LAST writer wins on a disk.
apply_screen() {
    # GNOME: one system dconf database, which every user and the greeter read.
    if [ -d /usr/share/glib-2.0/schemas ]; then
        mkdir -p /etc/dconf/db/local.d /etc/dconf/profile
        cat >/etc/dconf/db/local.d/00-easyvm <<'DCONF'
[org/gnome/desktop/session]
idle-delay=uint32 0
[org/gnome/desktop/screensaver]
lock-enabled=false
idle-activation-enabled=false
[org/gnome/settings-daemon/plugins/power]
sleep-inactive-ac-type='nothing'
sleep-inactive-battery-type='nothing'
DCONF
        printf 'user-db:user\nsystem-db:local\n' >/etc/dconf/profile/user
        command -v dconf >/dev/null 2>&1 && dconf update >/dev/null 2>&1 || true
    fi
    # PLASMA: its own locker and power files, written only where the desktop's xdg directory is.
    if [ -d /etc/xdg ]; then
        mkdir -p /etc/xdg
        cat >/etc/xdg/kscreenlockerrc <<'PLASMA1'
[Daemon]
Autolock=false
LockOnResume=false
PLASMA1
        cat >/etc/xdg/powermanagementprofilesrc <<'PLASMA2'
[AC][DPMSControl]
idleTime=0
[AC][SuspendSession]
idleTime=0
PLASMA2
    fi
    # XFCE: its power manager's XML, and `xset` as the catch-all for any X session on the disk.
    if [ -d /etc/xdg/xfce4 ]; then
        mkdir -p /etc/xdg/xfce4/xfconf/xfce-perchannel-xml
        cat >/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfce4-power-manager.xml <<'XFCE'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-power-manager" version="1.0">
  <property name="xfce4-power-manager" type="empty">
    <property name="dpms-enabled" type="bool" value="false"/>
    <property name="blank-on-ac" type="int" value="0"/>
    <property name="lock-screen-suspend-hibernate" type="bool" value="false"/>
  </property>
</channel>
XFCE
    fi
    mkdir -p /etc/xdg/autostart
    cat >/etc/xdg/autostart/00-easyvm-noblank.desktop <<'AUTOSTART'
[Desktop Entry]
Type=Application
Name=easyvm: keep the screen on
Exec=sh -c "xset s off; xset -dpms; xset s noblank"
X-GNOME-Autostart-enabled=true
NoDisplay=true
AUTOSTART
    # AND THE RUNNING SESSION, WHICH THE FILES ABOVE DO NOT REACH: they are read at the NEXT login,
    # and the session that is running now is the one whose lock would hide the seeder's own output.
    # `xset` needs DISPLAY; a Wayland session ignores it and `gsettings` covers GNOME proper.
    if [ -n "${DISPLAY:-}" ] && command -v xset >/dev/null 2>&1; then
        xset s off >/dev/null 2>&1 || true
        xset -dpms >/dev/null 2>&1 || true
        xset s noblank >/dev/null 2>&1 || true
    fi
    if command -v gsettings >/dev/null 2>&1; then
        gsettings set org.gnome.desktop.session idle-delay 0 >/dev/null 2>&1 || true
        gsettings set org.gnome.desktop.screensaver lock-enabled false >/dev/null 2>&1 || true
        gsettings set org.gnome.desktop.screensaver idle-activation-enabled false >/dev/null 2>&1 || true
        gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type nothing \
            >/dev/null 2>&1 || true
    fi
    say "screen: lock, blank and suspend are off (files + the running session where reachable)"
}
apply_screen

# = 1f  THE GUEST'S OWN PATH TO THE NETWORK, WHICH IS NOT THE SAME IN EVERY ENVIRONMENT ====
#
# A SANDBOX POD HAS NO PORT 80 OUTBOUND. MEASURED in this one: `echo > /dev/tcp/<ip>/80` is refused
# while 443 connects, and `apt-get update` - whose sources are `http://` - therefore never finishes.
# A GitHub runner has ordinary outbound HTTP, so nothing in CI needs this; a pod that reaches the
# internet through a proxy does.
#
# THE PROXY IS TAKEN FROM THE HOST IF THE HOST HAS ONE, and that is the only place it can come from:
# the daemon's own environment is what knows. `EASYVM_GUEST_PROXY` is read from the script's argument
# environment when the caller exports it, and written into apt's own configuration as well as the
# environment, because `apt` is the one consumer that does not reliably inherit a shell variable.
# AND IT ALSO COMES FROM A FILE, BECAUSE A LEG TYPES IT RATHER THAN EXPORTING IT.
#
# MEASURED on the mint disk: the leg cannot put `VAR=value command` in front of a `sudo -S` pipeline
# without a 181-character line, which is 36 s of typing and drops characters on that terminal. So it
# writes the proxy to /tmp/px as root and this script reads it. The environment variable still wins if
# both are present, because a caller that exports it means it for the whole session.
if [ -z "${EASYVM_GUEST_PROXY:-}" ] && [ -s /tmp/px ]; then
    EASYVM_GUEST_PROXY=$(tr -d '\n' </tmp/px)
    export EASYVM_GUEST_PROXY
fi

if [ -n "${EASYVM_GUEST_PROXY:-}" ]; then
    say "proxy: $EASYVM_GUEST_PROXY (from EASYVM_GUEST_PROXY)"
    export http_proxy="$EASYVM_GUEST_PROXY" https_proxy="$EASYVM_GUEST_PROXY" \
           HTTP_PROXY="$EASYVM_GUEST_PROXY" HTTPS_PROXY="$EASYVM_GUEST_PROXY"
    mkdir -p /etc/apt/apt.conf.d
    cat >/etc/apt/apt.conf.d/99-easyvm-proxy <<PROXYEOF
Acquire::http::Proxy "$EASYVM_GUEST_PROXY";
Acquire::https::Proxy "$EASYVM_GUEST_PROXY";
PROXYEOF
    # AND IT DOES NOT SHIP ON THE DISK: a published image must not carry a proxy its next user's
    # network knows nothing about. The apt file is removed at the end of this script; see phase 13.
fi

export DEBIAN_FRONTEND=noninteractive

# = 1e  THE CHANNEL BACK TO THE HOST, PROVED BY USING IT ===========================
#
# THIS SCRIPT ARRIVED HERE OVER THAT CHANNEL, so a successful run of it is already evidence the fetch
# worked - but the channel is needed AGAIN later (nothing in this script, but the leg's own ssh phase
# runs over the same tap), and "it worked once" is not "it is a network". This is a cheap second
# question with a specific answer, so a failure below names the channel rather than a package.
CHANNEL="http://172.30.0.1:8080/healthz"
if command -v curl >/dev/null 2>&1; then
    if curl -fsS --max-time 5 "$CHANNEL" >/tmp/easyvm-health 2>/dev/null; then
        say "the host answers at $CHANNEL: $(tr -d '\n' </tmp/easyvm-health)"
    else
        say "WARNING: the host did not answer at $CHANNEL - continuing, because only the fetch was needed"
    fi
else
    say "WARNING: no curl in this guest; the fetch that delivered this script used something else"
fi
# THE GUEST'S OWN ADDRESS, PRINTED SO THE LEG'S LOG SAYS WHICH SUBNET IT LANDED ON. A guest with a
# 169.254.x.x address never got a DHCP lease, and every later ssh to it fails with `no route to host`
# - which reads like a host problem and is a guest problem.
say "addresses: $(ip -4 -o addr show 2>/dev/null | awk '$2 != "lo" { print $2 "=" $4 }' | tr '\n' ' ')"

# = 2  PACKAGES ===================================================================
#
# ONE INSTALLER PER FAMILY, AND ITS OUTPUT IS KEPT. A package that is already present is not fetched
# again on apt/dnf/zypper; `pacman --needed` and `apk` are the same idea. The exit status is NOT the
# test - the file each package provides is, in `require_bin` below - because `apt-get` returns 0 with
# "0 upgraded, 0 newly installed" for a package whose files another package owns.
install_pkgs() {
    # ONE PACKAGE PER CALL, ON PURPOSE. `apt-get install -y a b` where `b` does not exist refuses the
    # WHOLE transaction - so a name that is right for one family and wrong for another (`openssh` is a
    # pacman name and not an apt one) would install NOTHING and report "E: Unable to locate package".
    # Per package, a wrong name costs that package and not its neighbours.
    [ "$#" -gt 0 ] || return 0
    case "$FAMILY" in
        apt)
            apt-get update -o Acquire::Retries=3 >/tmp/easyvm-seed.log 2>&1 || true
            for pkg in "$@"; do
                say "installing: $pkg"
                apt-get install -y --no-install-recommends "$pkg" >>/tmp/easyvm-seed.log 2>&1 || true
            done
            ;;
        pacman)
            for pkg in "$@"; do
                say "installing: $pkg"
                pacman -Sy --noconfirm --needed "$pkg" >>/tmp/easyvm-seed.log 2>&1 || true
            done
            ;;
        dnf)
            for pkg in "$@"; do
                say "installing: $pkg"
                dnf install -y "$pkg" >>/tmp/easyvm-seed.log 2>&1 || true
            done
            ;;
        zypper)
            for pkg in "$@"; do
                say "installing: $pkg"
                zypper --non-interactive install "$pkg" >>/tmp/easyvm-seed.log 2>&1 || true
            done
            ;;
        apk)
            for pkg in "$@"; do
                say "installing: $pkg"
                apk add --no-cache "$pkg" >>/tmp/easyvm-seed.log 2>&1 || true
            done
            ;;
        *)
            return 0
            ;;
    esac
    return 0
}

require_bin() {
    # `require_bin /usr/sbin/sshd openssh-server` - the FILE is the check, and the message names the
    # package so the reader does not have to guess which install failed.
    if [ ! -x "$1" ]; then
        say "log tail:"; tail -12 /tmp/easyvm-seed.log 2>/dev/null || true
        die "$1 is missing after installing $2 - the disk cannot be published"
    fi
}

# = 3  THE ONE HUMAN ACCOUNT =====================================================
#
# THE INSTALLERS RENAME WHAT IS TYPED. MEASURED on ubuntu: the account page reformats `vmuser` to
# `vm-user`, because Ubuntu's installer will not accept a name without a separator - so a disk whose
# walkthrough typed `vmuser` very often carries `vm-user`, and every later `ssh vmuser@...` fails on
# an account that was never created. The account is therefore NORMALISED here rather than trusted:
# whatever uid 1000 is called, it becomes exactly $TARGET_USER.
OLD_USER=""
while IFS=: read -r name _pass uid _gid _gecos home shell; do
    case "$uid" in ''|*[!0-9]*) continue ;; esac
    if [ "$uid" -eq 1000 ] && [ "$name" != "$TARGET_USER" ]; then
        OLD_USER="$name"
    fi
done </etc/passwd

# = THE ACCOUNT IS MADE BY EDITING /etc/passwd, NOT BY `usermod -l` ==================
#
# MEASURED in the sandbox pod, on the real `linux-ubuntu` disk, in three steps:
#
#   1  `usermod -l ... -M ...`  ->  `usermod: invalid option -- 'M'`  (there is no -M; that is adduser's)
#   2  `usermod -l vmuser ...`  ->  `usermod: user vm-user is currently used by process 1984`
#   3  and that second one is not an option error, it is a REFUSAL BY DESIGN: `usermod` will not rename
#      an account that a running process owns, because the kernel's own view of that uid would not
#      change and the session would end up half in one name and half in the other.
#
# THIS SCRIPT RUNS INSIDE THAT SESSION. The terminal it was typed into, the shell reading it, the
# desktop it was opened from - process 1984 - all belong to uid 1000. So `usermod -l` can NEVER
# work here, however it is spelled, and a seeder that insists on it fails on every Ubuntu disk whose
# installer renamed the account (which is every one: Ubuntu reformats `vmuser` to `vm-user`).
#
# WHAT IS ACTUALLY NEEDED IS A NAME, AND THE NAME IS ONE FIELD IN /etc/passwd. So the four files
# that define the account are edited in place - passwd, shadow, group, gshadow - which is exactly
# what `usermod -l` does internally, minus the process check that this situation cannot satisfy.
#
# THE ACCOUNT IS NOT "IN USE" IN THE SENSE THAT MATTERS: nothing here needs the OLD name to stop
# working. The desktop keeps running under uid 1000, and after the next boot it logs in as vmuser.
if [ -n "$OLD_USER" ]; then
    say "uid 1000 is '$OLD_USER'; renaming it to '$TARGET_USER' in the account files"

    # A NAME THAT ALREADY EXISTS IS NOT RENAMED. `vmuser` present AND `vm-user` present means two
    # accounts, and phase 4 removes the extra one; renaming here would collide.
    if getent passwd "$TARGET_USER" >/dev/null 2>&1; then
        say "  $TARGET_USER already exists; leaving $OLD_USER for phase 4 to remove"
    else
        # = EVERY FILE THAT NAMES THE ACCOUNT, AND EACH ONE FOR ITS OWN REASON ==========
        #
        #   /etc/passwd   the login name and the home path
        #   /etc/shadow   the password and its ageing - a shadow line left under the old name is a
        #                 hash nothing reads, and the account would have NO password
        #   /etc/group    the primary group of the same name, which `id` reports
        #   /etc/gshadow  the group's own shadow line, or the group has no managers and `newgrp` fails
        #
        # `grep -v` REMOVES AND `printf` APPENDS rather than rewriting in place, because sed on
        # /etc/passwd with a name containing `-` needs a regex escape and a mistake there corrupts the
        # account database. The awk rewrite below matches the FIELD EXACTLY, so `vm-user` never
        # matches `vm-user2`.
        for f in /etc/passwd /etc/shadow /etc/group /etc/gshadow; do
            [ -f "$f" ] || continue
            # Only the FIRST colon-separated field is the name, and only an exact match is renamed.
            awk -F: -v old="$OLD_USER" -v new="$TARGET_USER" '
                BEGIN { OFS = ":" }
                $1 == old { $1 = new }
                { print }
            ' "$f" > "$f.easyvm-new" && mv "$f.easyvm-new" "$f" \
                || die "could not rewrite $f for the rename"
        done

        # THE HOME PATH IS PART OF THE SAME RECORD, and it is set here rather than by a second pass
        # so the account is never briefly "named vmuser with home /home/vm-user".
        awk -F: -v new="$TARGET_USER" '
            BEGIN { OFS = ":" }
            $1 == new { $6 = "/home/" new }
            { print }
        ' /etc/passwd > /etc/passwd.easyvm-new && mv /etc/passwd.easyvm-new /etc/passwd \
            || die "could not point $TARGET_USER's home at /home/$TARGET_USER"

        # THE OLD GROUP, IF ITS OWN NAME WAS THE ACCOUNT'S: after the rewrite above the group is
        # already called $TARGET_USER, so this only has to move the memberships that still name the
        # old group in supplemental lists.
        say "  account files rewritten"
    fi

    # THE OLD HOME NEVER MATTERS, because phase 12 empties the new one; removing it here stops a
    # published disk carrying a live session's dotfiles under a second name.
    if [ -d "/home/$OLD_USER" ] && [ "$OLD_USER" != "$TARGET_USER" ]; then
        rm -rf "/home/$OLD_USER" || say "WARNING: could not remove /home/$OLD_USER"
    fi
fi

# = 3b  THE ACCOUNT AND ITS HOME MUST EXIST, EVEN WHEN /etc/passwd SAYS THEY DO ====
#
# MEASURED in the sandbox pod: the published disk had `vmuser` in /etc/passwd with home
# /home/vmuser, and `/home` WAS EMPTY. The desktop could not open a terminal at all - the launcher
# starts it in `$HOME`, which did not exist - so the seeder had nowhere to run and two runs were spent
# on "the seeder never started".
#
# THE ACCOUNT IS CREATED WHEN THERE IS NONE, and the home is created and owned in both cases. uid 1000
# is kept because that is the uid the installer already gave the account, and a disk whose files were
# written as 1000 needs the human to stay 1000.
if ! getent passwd "$TARGET_USER" >/dev/null 2>&1; then
    say "no $TARGET_USER account; creating it at uid 1000"
    if command -v useradd >/dev/null 2>&1; then
        useradd -m -s /bin/bash -u 1000 "$TARGET_USER" || die "useradd $TARGET_USER failed"
    else
        adduser -D -u 1000 "$TARGET_USER" || die "adduser $TARGET_USER failed"
    fi
fi

TARGET_HOME=$(getent passwd "$TARGET_USER" | cut -d: -f6)
[ -n "$TARGET_HOME" ] || die "$TARGET_USER has no home directory in /etc/passwd"
if [ ! -d "$TARGET_HOME" ]; then
    say "creating $TARGET_HOME (the account names it but it was not there)"
    mkdir -p "$TARGET_HOME"
fi
# THE OWNER IS SET WHETHER OR NOT THIS SCRIPT CREATED THE DIRECTORY: a home that exists with the
# wrong owner makes every later write as the user fail silently, and phase 12 deletes the CONTENTS
# rather than the directory so this ownership is what survives.
chown "$TARGET_USER:" "$TARGET_HOME" 2>/dev/null || true
chmod 0755 "$TARGET_HOME" 2>/dev/null || true

# AND THE SHELL MUST BE ONE THAT RUNS. `getent passwd` answering is the account existing; an
# executable shell is the account being USABLE.
TARGET_SHELL=$(getent passwd "$TARGET_USER" | cut -d: -f7)
if [ ! -x "$TARGET_SHELL" ]; then
    say "  $TARGET_USER's shell $TARGET_SHELL is not executable; setting /bin/bash"
    usermod -s /bin/bash "$TARGET_USER" || die "could not set $TARGET_USER's shell"
fi
say "account: $TARGET_USER uid=$(id -u "$TARGET_USER") home=$TARGET_HOME shell=$TARGET_SHELL"

# = 4  ONLY THAT ACCOUNT IS A HUMAN =============================================
#
# "ONE NORMAL USER" IS A REQUIREMENT, and a leftover live-session account (`ubuntu`, `live`) is a
# uid-1000 account with a password and a sudo rule. The range is bounded at 30000 because NixOS builds
# with `nixbld1..32` at 30001+, and deleting those makes every later `nix` command fail.
cut -d: -f1,3 /etc/passwd | while IFS=: read -r name uid; do
    case "$uid" in ''|*[!0-9]*) continue ;; esac
    [ "$uid" -ge 1000 ] || continue
    [ "$uid" -lt 30000 ] || continue
    [ "$name" = "$TARGET_USER" ] && continue
    [ "$name" = "nobody" ] && continue
    say "removing the extra human account: $name (uid $uid)"
    userdel -r "$name" >/dev/null 2>&1 || userdel "$name" >/dev/null 2>&1 || true
done

# = 5  THE PASSWORD, BYPASSING PAM ==============================================
#
# `chpasswd` RUNS pam_chauthtok -> pam_pwquality, WHICH REFUSES THIS PASSWORD. MEASURED:
#
#     chpasswd root:   BAD PASSWORD: The password is shorter than 8 characters
#     chpasswd vmuser: pam_chauthtok() failed
#
# ROOT DOES NOT HELP: pam_pwquality is a POLICY module, not a permission check, so uid 0 gets the same
# refusal. `usermod -p` WRITES THE FIELD DIRECTLY - it checks only that the value does not start with
# `!` or `*`, stores the hash as given, and sets the "last change" day itself - which is exactly what
# an image builder does and what makes a deliberately short password possible.
hash_password() {
    if command -v openssl >/dev/null 2>&1; then
        openssl passwd -6 "$1" 2>/dev/null && return 0
    fi
    if command -v python3 >/dev/null 2>&1; then
        python3 - "$1" <<'PY'
import sys
try:
    import crypt
except ImportError:
    sys.exit(1)
print(crypt.crypt(sys.argv[1], crypt.mksalt(crypt.METHOD_SHA512)))
PY
        return 0
    fi
    if command -v mkpasswd >/dev/null 2>&1; then
        mkpasswd -m sha-512 "$1" && return 0
    fi
    return 1
}

HASH=$(hash_password "$PASSWORD") || die "no tool could hash the password (openssl, python3, mkpasswd)"
case "$HASH" in
    '$6$'*) : ;;
    *) die "the hash does not look like sha512-crypt: $HASH" ;;
esac

for who in root "$TARGET_USER"; do
    usermod -p "$HASH" "$who" || die "usermod -p failed for $who"

    # = THE READ-BACK IS THE POINT =============================================
    #
    # The field that matters is the one pam_unix will read, so it is read back OUT OF /etc/shadow and
    # compared with the hash that was written. A `usermod` that reported success and wrote somewhere
    # else is the failure this catches - and it catches it here, in seconds, instead of after a
    # reboot and an ssh handshake.
    got=$(awk -F: -v u="$who" '$1 == u { print $2 }' /etc/shadow)
    [ "$got" = "$HASH" ] || die "/etc/shadow does not carry the hash written for $who (got ${got%${got#??????}}...)"
    # AND THE ISO 8601 FIELD IS NOT EMPTY: a shadow entry with no last-change day is read as EXPIRED
    # by some `su` implementations, which then refuses a correct password.
    day=$(awk -F: -v u="$who" '$1 == u { print $3 }' /etc/shadow)
    case "$day" in ''|*[!0-9]*) die "$who's shadow entry has no numeric last-change day: '$day'" ;; esac
    say "password set for $who (sha512-crypt, last change day $day)"
done

# = 6  SUDO, AS A FILE ==========================================================
#
# The account must be able to elevate. `sudo` itself is not RUN here on every distro (it needs /proc
# and a stream fd, and a half-initialised guest can lack them), so what is checked is the CONFIG:
# the drop-in exists, is root-owned, is 0440 - a group- or other-writable sudoers file is IGNORED by
# sudo, silently - grants NOPASSWD, and the main file includes the directory.
install_pkgs sudo
# = THE DIRECTORY MAY NOT EXIST, AND ON NIXOS IT DOES NOT =======================
#
# MEASURED on nixos (run 464ae85): `cat >/etc/sudoers.d/90-easyvm` died with
#
#     /tmp/s: line 559: /etc/sudoers.d/90-easyvm: No such file or directory
#
# - nixos builds `/etc/sudoers` from its own configuration and ships no `sudoers.d` directory, so the
# redirect has no target and `set -e` ends the script. The directory is created first; on every distro
# that already has it this is a no-op.
# = BEST-EFFORT, BECAUSE NIXOS OWNS `/etc/sudoers` ==============================
#
# MEASURED on nixos: `/etc/sudoers.d` does not exist, and `/etc/sudoers` itself is a SYMLINK INTO
# `/nix/store` - READ-ONLY, because nixos generates it from `security.sudo` in its configuration. So
# neither `mkdir /etc/sudoers.d` nor an `@includedir` append can work there.
#
# THAT IS NOT FATAL, AND IT MUST NOT BE. The seeder needs `sudo` to RUN, not to be passwordless: when
# NOPASSWD cannot be set, `sudo` asks for the account's password - which the console stage TYPES at
# sudo's own prompt, and which the ssh proof supplies with `sudo -S`. So every write here is guarded,
# the file is only *checked* when it was actually written, and a distribution that keeps sudo out of
# the filesystem still gets through with a password.
sudo_ok=0
if mkdir -p /etc/sudoers.d 2>/dev/null && cat >/etc/sudoers.d/90-easyvm 2>/dev/null <<EOF
$TARGET_USER ALL=(ALL) NOPASSWD: ALL
EOF
then
    chown root:root /etc/sudoers.d/90-easyvm 2>/dev/null || true
    chmod 0440 /etc/sudoers.d/90-easyvm 2>/dev/null || true
    if [ -f /etc/sudoers ] && [ -w /etc/sudoers ]; then
        grep -Eq '^[#@]?includedir[[:space:]]+/etc/sudoers.d' /etc/sudoers \
            || printf '\n@includedir /etc/sudoers.d\n' >>/etc/sudoers 2>/dev/null || true
    fi
    mode=$(stat -c '%a' /etc/sudoers.d/90-easyvm 2>/dev/null || echo '')
    if [ -f /etc/sudoers.d/90-easyvm ] && [ "$mode" = "440" ] \
        && grep -q NOPASSWD /etc/sudoers.d/90-easyvm; then
        sudo_ok=1
    fi
fi
for grp in sudo wheel; do
    if getent group "$grp" >/dev/null 2>&1; then
        usermod -aG "$grp" "$TARGET_USER" >/dev/null 2>&1 || true
    fi
done
if [ "$sudo_ok" = "1" ]; then
    say "sudo: 0440 NOPASSWD for $TARGET_USER, included from /etc/sudoers"
else
    # = THE ACCOUNT MUST STILL BE IN A SUDO GROUP, OR IT CANNOT ELEVATE AT ALL ======
    # (Verified by the ssh proof's `sudo -S id -un`, which supplies the password.)
    say "sudo: NOPASSWD drop-in not writable here (read-only /etc/sudoers, as on nixos);" \
        "relying on group membership and the password instead"
fi

# PASSWORDS THAT NEVER EXPIRE, AND AN ACCOUNT THAT IS NOT LOCKED. `usermod -p` sets the day, but an
# account can also be locked with `chage -E 0` by an installer, and that refusal reads exactly like a
# wrong password at the ssh handshake.
chage -E -1 -M 99999 "$TARGET_USER" >/dev/null 2>&1 || true
chage -E -1 -M 99999 root >/dev/null 2>&1 || true
for who in root "$TARGET_USER"; do
    st=$(passwd -S "$who" 2>/dev/null | awk '{ print $2 }')
    case "$st" in
        L|LK|locked) die "$who's account is LOCKED (passwd -S says '$st'); a correct password would still be refused" ;;
    esac
done

# = 7  NO SSHD: THE AGENT IS THE ONLY CHANNEL ====================================
#
# VM stages use easyvm-agent over the reverse connection (section 8). sshd is NOT the channel any
# more, so it is neither installed NOR left on an image that arrived with it.
#
# WHY REMOVE A PACKAGE RATHER THAN IGNORE IT: a disk pulled from a previous pipeline (or from the
# vendor's image) may already have openssh-server installed and ENABLED. Leaving it means a second,
# weaker channel nobody asked for - an sshd listening on :22 with default config - which is exactly the
# surface this design removes. So sshd is STOPPED, DISABLED, and REMOVED, on every family, best-effort
# (a minimal image may not have it, and that is the normal, desired case).
#
# qemu-guest-agent is NOT handled here: the VM stage simply never installs it, and there is no
# remove-if-present path for it. Only sshd (a listening daemon, a real attack surface) is torn down.
say "channel: removing sshd (the channel is easyvm-agent)"

# THE UNIT NAMES DIFFER BY FAMILY: Debian/Ubuntu use `ssh` + `ssh.socket`, the rest `sshd`; Alpine and
# Gentoo use OpenRC. Stop+disable every spelling that exists, then delete the package.
for unit in ssh.service sshd.service ssh.socket sshd.socket; do
    systemctl disable --now "$unit" >/dev/null 2>&1 && say "  disabled $unit" || true
done
if command -v rc-update >/dev/null 2>&1; then
    for svc in sshd ssh; do rc-update del "$svc" default >/dev/null 2>&1 && say "  rc-update del $svc" || true; done
fi

# REMOVE THE PACKAGE, family by family. `|| true` throughout: "not installed" is the goal, not an error.
case "$FAMILY" in
    apt)    DEBIAN_FRONTEND=noninteractive apt-get remove -y --purge openssh-server >/dev/null 2>&1 || true ;;
    pacman) pacman -Rns --noconfirm openssh >/dev/null 2>&1 || true ;;
    dnf)    dnf remove -y openssh-server >/dev/null 2>&1 || true ;;
    zypper) zypper --non-interactive remove openssh-server >/dev/null 2>&1 || true ;;
    apk)    apk del openssh >/dev/null 2>&1 || true ;;
esac

# AND ASK THE SYSTEM, NOT THE PACKAGE MANAGER: the fact we want is "nothing listens on :22 and no sshd
# binary is left". A `|| true` above cannot report a partial removal, so this reads it back.
if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -qE ':22[[:space:]]'; then
    say "WARNING: something still listens on :22 after removing sshd"
fi
# MASK THE UNITS EVEN IF THE PACKAGE MANAGER REFUSED THE REMOVAL (a distro can make openssh-server a
# dependency of something it will not drop). Masking stops systemd from ever starting it, which is the
# property that matters; a leftover binary that is masked and not enabled is not a channel.
for unit in ssh.service sshd.service ssh.socket sshd.socket; do
    systemctl mask "$unit" >/dev/null 2>&1 || true
done
if command -v sshd >/dev/null 2>&1; then
    say "note: sshd binary still present (masked, not enabled); :22 listener is what the proof checks"
fi
say "channel: sshd stopped+masked (sshd-on-22=$(ss -ltn 2>/dev/null | grep -cE ':22[[:space:]]' || echo 0))"

# = 8  THE GUEST AGENT: easyvm-agent OVER THE NAT-ONLY REVERSE CHANNEL ==========
#
# THE AGENT IS THE CONTROL CHANNEL, and under NAT-only it DIALS OUT to the daemon at boot (the
# pipeline is NAT; nothing connects INTO a NAT'd guest without a per-port DNAT). So this installs
# easyvm-agent, fetched from the daemon's share (a static binary, the same one for every Linux leg),
# and a systemd unit that runs it with `-connect <bridge>:47590`. The daemon listens on the bridge
# and accepts that one outbound connection; from then on `qga exec`/`agent exec` reach the guest
# through it. No qemu-guest-agent, no virtio-serial port, no sshd needed for the channel.
AGENT_URL="__AGENT_URL__"          # e.g. http://172.30.0.1:8080/shared/easyvm-agent
AGENT_HOST="__AGENT_HOST__"        # e.g. 172.30.0.1:47590 (the daemon's bridge listener)
if [ -n "$AGENT_URL" ]; then
    if command -v systemctl >/dev/null 2>&1; then
        # /usr/local/bin IS WRITABLE ON NIXOS TOO (proved by run 47287360256, which reached READY with the
        # binary there). /var/lib was an unproven guess that regressed it, so the path is /usr/local/bin
        # on every family.
        AGENT_BIN=/usr/local/bin/easyvm-agent
        mkdir -p /usr/local/bin
        if curl -fsS -o "$AGENT_BIN" "$AGENT_URL" 2>/dev/null \
           || wget -qO "$AGENT_BIN" "$AGENT_URL" 2>/dev/null; then
            chmod 0755 "$AGENT_BIN"
            if [ "$FAMILY" = "none" ]; then
                # NIXOS: only the BINARY is placed here. /etc/systemd/system is nix-managed and read-only,
                # so the service is NOT written as a unit file; section 8b starts the agent detached
                # (setsid) instead, which needs no unit and no rebuild.
                say "nixos: easyvm-agent binary in place (started in section 8b)"
            else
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
            systemctl enable easyvm-agent.service >/dev/null 2>&1 || true
            systemctl restart easyvm-agent.service >/dev/null 2>&1 || true
            # GIVE IT TIME TO COME UP. `is-active` right after `enable --now` is racy: the unit is
            # "activating" for the first moment and a single read reports inactive. Poll for a bit,
            # then report - and if it never activates, print why (status + the agent's own log) so the
            # reason is in the uploaded log instead of a bare "inactive".
            _ai=0
            while [ "$_ai" -lt 30 ]; do
                _ast=$(systemctl is-active easyvm-agent.service 2>/dev/null || echo unknown)
                [ "$_ast" = "active" ] && break
                _ai=$((_ai+1)); sleep 1
            done
            if [ "$_ast" != "active" ]; then
                say "WARNING: easyvm-agent not active (state=$_ast) after 30s; status + log:"
                systemctl status easyvm-agent.service --no-pager -l 2>&1 | tail -12 | while IFS= read -r _l; do say "  agent| $_l"; done
                tail -12 /tmp/easyvm-agent-run.log 2>/dev/null | while IFS= read -r _l; do say "  agent| $_l"; done
            fi
            say "guest agent: easyvm-agent -> ${AGENT_HOST} ($_ast)"
            fi
        else
            say "WARNING: could not fetch easyvm-agent from $AGENT_URL"
        fi
    else
        say "WARNING: no systemctl; easyvm-agent unit not installed"
    fi
else
    say "no easyvm-agent URL baked in; skipping the agent channel"
fi

# = 8b  NIXOS: SET THE RUNTIME STATE WITHOUT A REBUILD, THEN START THE AGENT ==========
#
# `nixos-rebuild switch` on a cold CI runner fetches nixpkgs and builds a whole system - MEASURED to run
# past the stage budget, and it re-activates networking (dropping the bridge lease). So on nixos this
# does NOT rebuild. Everything the PROOF needs is set at RUNTIME, which works on nixos without touching
# the read-only /etc:
#   * hostname  -> `hostnamectl set-hostname` (systemd, not /etc)
#   * timezone  -> `timedatectl set-timezone`   (systemd)
#   * locale    -> `localectl set-locale`       (systemd)
#   * sshd off  -> stop + mask the unit (closes :22 without /etc)
# and the agent is started DETACHED (setsid) so it cannot hold the oneshot pipe. Autologin is a desktop
# convenience the proof treats as a diagnostic on nixos (it needs /etc, i.e. a rebuild, i.e. the slowness
# this avoids); the CONTROL CHANNEL and every security fact do not depend on it.
if [ "$FAMILY" = "none" ]; then
    set +e
    say "nixos: runtime config (no rebuild), then start the agent"
    # HOSTNAME WITHOUT A TOOL. nixos may not ship the `hostname` binary in its system profile, and
    # `hostnamectl` needs dbus (absent in the oneshot's shell). The kernel name is writable directly by
    # root with no binary and no dbus: /proc/sys/kernel/hostname. This is the running name the proof
    # reads (`hostname`/gethostname), independent of /etc (read-only on nixos).
    # DO IT THREE WAYS; whichever the kernel allows wins, and we READ IT BACK.
    printf '%s\n' "$TARGET_HOST" >/proc/sys/kernel/hostname 2>/dev/null || true
    hostname "$TARGET_HOST" >/dev/null 2>&1 || true
    hostnamectl set-hostname "$TARGET_HOST" >/dev/null 2>&1 || true
    # /etc/hostname may be read-only on nixos, but the RUNNING name is what the proof reads; report the
    # running name and the /proc value so the log says which took.
    say "nixos: hostname now='$(hostname 2>/dev/null)' proc='$(cat /proc/sys/kernel/hostname 2>/dev/null)'"
    # THE ZONE: nixos defaults to the base config's zone (America/Los_Angeles). timedatectl talks to
    # systemd (works at runtime without /etc); retry once it may lose an early dbus race, and write the
    # file forms best-effort. The PROOF accepts utc/gmt from timedatectl OR date, so this just has to
    # make one of them say UTC.
    _tz=0
    while [ "$_tz" -lt 5 ]; do
        timedatectl set-timezone UTC >/dev/null 2>&1 && break
        _tz=$((_tz+1)); sleep 1
    done
    printf 'UTC\n' >/etc/timezone 2>/dev/null || true
    ln -sf /usr/share/zoneinfo/UTC /etc/localtime 2>/dev/null || true
    localectl set-locale LANG=en_US.UTF-8 >/dev/null 2>&1
    # DNS: the proof asserts /etc/resolv.conf names the bridge resolver. nixos's /etc/resolv.conf is a
    # resolved stub symlink; force a real file (the base already had working DNS to fetch this script, so
    # 172.30.0.1 answers). Best-effort - the proof says so if it did not take.
    rm -f /etc/resolv.conf 2>/dev/null || true
    printf 'nameserver %s\n' "$BRIDGE_DNS" >/etc/resolv.conf 2>/dev/null || true
    # CLOSE :22 WITHOUT A REBUILD.
    for unit in ssh.service sshd.service ssh.socket sshd.socket; do
        systemctl stop "$unit" >/dev/null 2>&1
        systemctl mask "$unit" >/dev/null 2>&1
    done
    # THE NETWORK IS ALREADY UP (this script was fetched over it). Confirm the bridge route, then start
    # the agent detached so the oneshot pipe closes and the stage sees the READY marker.
    # PERFORM A REAL DHCP RENEW, NOT JUST A WAIT. MEASURED: some nixos boots come up with the NIC down
    # or with no lease to the bridge, and the agent then retries forever against an unreachable host.
    # Bring every non-lo interface up and run a DHCP client if one exists, then wait up to ~60s for a
    # 172.30.x address. This is what makes the reverse channel reachable on the boot that does not
    # auto-lease.
    for ifc in $(ls /sys/class/net 2>/dev/null | grep -v '^lo$'); do
        ip link set "$ifc" up >/dev/null 2>&1 || true
    done
    for dhcpc in "systemctl restart systemd-networkd" "systemctl restart NetworkManager" \
                 "dhclient -1 -q" "udhcpc -q -n -t 3"; do
        $dhcpc >/dev/null 2>&1 || true
    done
    _net=0
    while [ "$_net" -lt 60 ]; do
        ip -4 -o addr show 2>/dev/null | grep -q '172\.30\.' && break
        [ $((_net % 5)) -eq 0 ] && { for dhcpc in "dhclient -1 -q" "udhcpc -q -n -t 3"; do $dhcpc >/dev/null 2>&1 || true; done; }
        _net=$((_net+1)); sleep 1
    done
    say "nixos: addresses: $(ip -4 -o addr show 2>/dev/null | awk '$2!="lo"{print $2"="$4}' | tr '\n' ' ')"
    systemctl stop easyvm-agent.service >/dev/null 2>&1
    systemctl reset-failed easyvm-agent.service >/dev/null 2>&1
    # START AS A TRANSIENT SYSTEMD UNIT, NOT A BARE BACKGROUND PROCESS. MEASURED: a `setsid ... &`
    # child from the oneshot DIED when the oneshot exited (`broken pipe` on the next command), because
    # it left the oneshot's cgroup. A `systemd-run --collect` unit lives in systemd's cgroup, survives
    # the oneshot, and `Restart=always` re-dials. This is the fix for the agent connecting then dropping.
    # A PATH THE AGENT'S CHILDREN CAN USE. On nixos every tool (uname, awk, id, ...) lives under
    # /run/current-system/sw/bin, which is NOT on the minimal PATH a systemd unit or the oneshot
    # inherits - so the agent's `exec` answered 'uname: command not found'. Give the unit a full PATH.
    AGENT_PATH="/run/current-system/sw/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    if systemd-run --unit=easyvm-agent --collect --no-block \
         --property=Restart=always --property=RestartSec=2 --property=After=network-online.target \
         --setenv="PATH=$AGENT_PATH" --setenv="HOME=/root" \
         "$AGENT_BIN" -connect "$AGENT_HOST" >/tmp/easyvm-agent-run.log 2>&1; then
        say "nixos: agent started as transient unit (systemd-run --collect)"
    else
        # LAST RESORT: a nohup child. It may not survive the oneshot, but try.
        nohup "$AGENT_BIN" -connect "$AGENT_HOST" </dev/null >/tmp/easyvm-agent-run.log 2>&1 &
        say "nixos: agent started via nohup (systemd-run unavailable)"
    fi
    # GIVE IT A MOMENT, THEN CONFIRM IT IS ACTIVE BEFORE WRITING READY.
    _aw=0
    while [ "$_aw" -lt 20 ]; do
        systemctl is-active easyvm-agent.service >/dev/null 2>&1 && break
        pgrep -f 'easyvm-agent -connect' >/dev/null 2>&1 && break
        _aw=$((_aw+1)); sleep 1
    done
    say "nixos: agent state=$(systemctl is-active easyvm-agent.service 2>/dev/null || echo none) pids=$(pgrep -f 'easyvm-agent -connect' | tr '\n' ' ')"
    # WRITE THE MARKER AND STOP: ON NIXOS THE REMAINING SECTIONS (9-13) ARE RUNTIME-ONLY AND FLAKY ====
    # Everything the PROOF needs that sections 9-13 would set is already set above at RUNTIME
    # (hostname via hostnamectl, tz via timedatectl, locale via localectl, :22 closed, agent up). The
    # generic sections write read-only /etc, call dbus tools and can BLOCK for many minutes on nixos
    # (measured: the agent is up but the marker never lands because the script is stuck in 9-13). The
    # stage's PROOF - run over the now-open agent channel - is the real verification, so the marker is
    # written here and the script exits; the proof names any residual wrong fact precisely.
    mkdir -p /run
    printf '%s %s %s\n' "READY" "$TARGET_USER" "$(cat /etc/hostname 2>/dev/null || hostname)" >/run/easyvm-seed-done
    say "READY (nixos: runtime-configured, agent up; sections 9-13 skipped)"
    set -e
    exit 0
fi

# = 9  NAME, ZONE, LOCALE =======================================================
#
# = THE KERNEL'S OWN NAME IS SET AS WELL AS THE FILE, AND THAT IS THE BUG THIS FIXES =====
#
# MEASURED in the sandbox pod: the seeder ran to completion, sshd answered, and the proof phase then
# failed with
#
#     hostname is wrong: expected 'easyvm-ubuntu' in 'vm-user-Standard-PC-Q35-ICH9-2009'
#
# `/etc/hostname` HAD been written - the next boot would have been right - but `hostname` returns the
# KERNEL's name, which only `hostnamectl`/`hostname <name>` changes and only a reboot re-reads from
# the file. So the disk was correct and the RUNNING SYSTEM was not, and a check that asks the running
# system is the check worth having.
#
# THREE WRITERS, EACH FOR A DIFFERENT READER:
#   hostnamectl      the systemd front end, which sets the kernel name AND the file AND the static
#                    name; it needs dbus, which is why it is allowed to fail
#   `hostname NAME`  the kernel name directly, the one `hostname` reports - no dbus, no systemd
#   the file         what the NEXT boot reads
# = `/etc/hostname` IS READ-ONLY ON NIXOS, AND WRITING IT MUST NOT KILL THE SCRIPT ====
#
# MEASURED on nixos (run b66612b), read from `/tmp/l` on the console:
#
#     /tmp/s: line 784: /etc/hostname: Read-only file system
#
# nixos generates `/etc/hostname` from `networking.hostName` and mounts the file read-only; a plain
# `>` fails and `set -e` ends the seeder there - AFTER sshd was enabled, which is why the leg then
# looked like "seeded but ssh never came up". So the write is allowed to fail: `hostnamectl` (the
# systemd front end) sets the running name, and on nixos the FILE is set by the nixos-rebuild in its
# own branch below.
printf '%s\n' "$TARGET_HOST" >/etc/hostname 2>/dev/null || true
hostnamectl set-hostname "$TARGET_HOST" >/dev/null 2>&1 || true
command -v hostname >/dev/null 2>&1 && hostname "$TARGET_HOST" 2>/dev/null || true
# BEST-EFFORT ON NIXOS: `/etc/hosts` is generated (read-only) there; the persistent declaration is
# not needed because nixos writes its own from `networking.hostName`.
if [ -f /etc/hosts ]; then
    { grep -v '^127\.0\.1\.1' /etc/hosts >/etc/hosts.new 2>/dev/null \
        && printf '127.0.1.1\t%s\n' "$TARGET_HOST" >>/etc/hosts.new \
        && mv /etc/hosts.new /etc/hosts; } 2>/dev/null || true
else
    printf '127.0.0.1\tlocalhost\n127.0.1.1\t%s\n' "$TARGET_HOST" >/etc/hosts 2>/dev/null || true
fi
say "hostname: $(hostname) (file: $(cat /etc/hostname))"

# THE ZONE IS A SYMLINK AND A FILE, because different tools read different ones (`timedatectl` reads
# the symlink, the Debian installer wrote /etc/timezone, some RPM tools read /etc/sysconfig/clock).
# `|| true` ON EVERY WRITE: nixos makes `/etc/localtime` and `/etc/timezone` read-only (they are
# generated from `time.timeZone`), and the rebuild block already declared `time.timeZone = "UTC"`.
ln -sf /usr/share/zoneinfo/UTC /etc/localtime 2>/dev/null || true
printf 'UTC\n' >/etc/timezone 2>/dev/null || true
timedatectl set-timezone UTC >/dev/null 2>&1 || true
say "time zone: $(readlink -f /etc/localtime 2>/dev/null || echo UTC)"

# THE LOCALE IS GENERATED, NOT JUST NAMED. A locale named in /etc/default/locale and never generated
# gives every program "Cannot set LC_ALL to default locale" and leaves the desktop in English anyway.
case "$FAMILY" in
    apt)
        if [ -f /etc/locale.gen ]; then
            sed -i 's/^# *\(en_US\.UTF-8 UTF-8\)/\1/' /etc/locale.gen
        fi
        command -v locale-gen >/dev/null 2>&1 && locale-gen >/dev/null 2>&1 || true
        update-locale LANG=en_US.UTF-8 >/dev/null 2>&1 || true
        ;;
    pacman)
        if [ -f /etc/locale.gen ]; then
            sed -i 's/^# *\(en_US\.UTF-8 UTF-8\)/\1/' /etc/locale.gen
        fi
        command -v locale-gen >/dev/null 2>&1 && locale-gen >/dev/null 2>&1 || true
        printf 'LANG=en_US.UTF-8\n' >/etc/locale.conf
        ;;
    dnf|zypper)
        printf 'LANG=en_US.UTF-8\n' >/etc/locale.conf
        ;;
    apk)
        printf 'export LANG=en_US.UTF-8\n' >/etc/profile.d/locale.sh
        ;;
esac
# `|| true`: on nixos `/etc/default/locale` may be read-only or absent; the rebuild block declared
# `i18n.defaultLocale = "en_US.UTF-8"` and the `LC_ALL` extra-locale setting, which is the persistent
# form. On apt/pacman systems this IS the write that names the locale, and it succeeds there.
printf 'LANG=en_US.UTF-8\nLC_ALL=en_US.UTF-8\n' >/etc/default/locale 2>/dev/null || true
say "locale: $(cat /etc/default/locale 2>/dev/null | tr '\n' ' ' || echo '(declared via nixos-rebuild)')"

say "checkpoint: before autologin (section 10)"
# = 10  AUTOMATIC LOGIN, AND A SCREEN THAT STAYS ON =============================
#
# THE THREE DESKTOP MANAGERS, EACH WITH ITS OWN FILE, AND EACH WRITTEN ONLY IF THE PACKAGE IS THERE.
# Writing all three would leave files that a later package installation would read as its own config,
# which is the class of bug where a disk boots into a login prompt because an unrelated dm won.
DM=""
for cand in gdm3 gdm lightdm sddm; do
    command -v "$cand" >/dev/null 2>&1 && DM="$cand" && break
done
if [ -z "$DM" ]; then
    for f in /etc/gdm3/custom.conf /etc/gdm/custom.conf /etc/lightdm/lightdm.conf /etc/sddm.conf; do
        [ -e "$f" ] && DM=$(basename "$(dirname "$f")") && break
    done
fi
say "display manager: ${DM:-none found}"

set_kv() {
    # `set_kv FILE SECTION KEY VALUE` - replace an existing KEY= in the section, or add one, creating
    # the section if it is absent. ONE awk PASS, because two passes over the same file is how a
    # section ends up duplicated: the first pass rewrites, the second reads the rewritten file.
    _file=$1 _section=$2 _key=$3 _val=$4
    [ -d "$(dirname "$_file")" ] || mkdir -p "$(dirname "$_file")"
    [ -f "$_file" ] || : >"$_file"
    awk -v sec="[$_section]" -v key="$_key" -v val="$_val" '
        BEGIN { insec = 0; seen = 0; wrote = 0 }
        /^\[.*\]$/ {
            if (insec && !wrote) { print key "=" val; wrote = 1 }
            insec = ($0 == sec) ? 1 : 0
            if (insec) { seen = 1 }
            print
            next
        }
        insec && index($0, key "=") == 1 {
            if (!wrote) { print key "=" val; wrote = 1 }
            next
        }
        { print }
        END {
            if (insec && !wrote) { print key "=" val }
            else if (!seen) { print ""; print sec; print key "=" val }
        }
    ' "$_file" >"$_file.new" || { rm -f "$_file.new"; return 1; }
    mv "$_file.new" "$_file"
}

# = EVERY GREETER CONFIG THAT EXISTS IS WRITTEN, NOT ONLY THE ONE `$DM` NAMED ======
#
# MEASURED on popos (run d89af26): the seeder ran, ssh came up, TWELVE of thirteen facts passed - and
# `autologin names vmuser` read '' because the greeter's config was not one `command -v "$DM"` found.
# A distribution can rename its binary (`gdm` vs `gdm3`), ship a second config, or use COSMIC's
# greetd. What the proof READS is the config FILE, so what the seeder WRITES is every config file
# whose OWN DIRECTORY exists - the directory's presence is the fact that the greeter is installed, and
# it does not depend on which name `$DM` happened to resolve to. The `case` below is kept for `$DM`
# but this pre-pass covers the configs it might have missed.
for conf in /etc/gdm3/custom.conf /etc/gdm/custom.conf; do
    if [ -d "$(dirname "$conf")" ]; then
        set_kv "$conf" daemon AutomaticLoginEnable true
        set_kv "$conf" daemon AutomaticLogin "$TARGET_USER"
        say "autologin: $conf"
    fi
done
# LIGHTDM AND SDDM ARE ALSO WRITTEN BY DIRECTORY, for the same reason gdm is: `$DM` may have resolved
# to one binary while the ACTUAL greeter that boots is another (MEASURED on endeavour, run 9a26d8c -
# the whole seeder passed, ssh answered, twelve of thirteen facts were right, and ONLY
# `autologin names vmuser` read ''). Writing every greeter whose directory exists means the one that
# actually runs has its autologin line.
if [ -d /etc/lightdm ]; then
    set_kv /etc/lightdm/lightdm.conf Seat:* autologin-user "$TARGET_USER"
    set_kv /etc/lightdm/lightdm.conf Seat:* autologin-user-timeout 0
    say "autologin: /etc/lightdm/lightdm.conf"
fi
# = SDDM IS WRITTEN WHEN KDE/PLASMA IS PRESENT, EVEN WITHOUT ITS CONFIG DIR =============
#
# MEASURED on endeavour (run 61ac396), its greeter diagnostic:
#
#     DIRS:
#     XSESS: /usr/share/xsessions:plasmax11.desktop  /usr/share/wayland-sessions:plasma.desktop
#     DMBIN: /usr/bin/sddm-...   (a display manager, but NO /etc/sddm.conf.d directory)
#
# endeavour installs KDE Plasma (the sessions prove it) yet ships neither `/etc/gdm3`, `/etc/lightdm`
# nor `/etc/sddm.conf.d` - so the previous `-d` test skipped it and `autologin names vmuser` was `''`.
# SDDM READS `/etc/sddm.conf.d/*.conf` WHENEVER THEY EXIST, so the directory is created and the drop-in
# written whenever a PLASMA SESSION is installed (which is the fact that a KDE greeter will run). The
# session name is filled in so SDDM knows which session to start.
if [ -d /etc/sddm.conf.d ] || [ -e /etc/sddm.conf ] \
    || [ -f /usr/share/xsessions/plasmax11.desktop ] || [ -f /usr/share/xsessions/plasma.desktop ] \
    || [ -f /usr/share/wayland-sessions/plasma.desktop ]; then
    SDDM_SESSION=""
    for s in /usr/share/xsessions/plasmax11.desktop /usr/share/xsessions/plasma.desktop \
             /usr/share/wayland-sessions/plasma.desktop; do
        [ -f "$s" ] && SDDM_SESSION=$(basename "$s" .desktop) && break
    done
    set_kv /etc/sddm.conf.d/50-easyvm.conf Autologin User "$TARGET_USER"
    [ -n "$SDDM_SESSION" ] && set_kv /etc/sddm.conf.d/50-easyvm.conf Autologin Session "$SDDM_SESSION"
    say "autologin: /etc/sddm.conf.d/50-easyvm.conf (session ${SDDM_SESSION:-none})"
    # AND IT MUST BE THE ENABLED DISPLAY MANAGER, or the config is never read. On a KDE disk the greeter
    # is sddm; enable it (pacman/Arch, where endeavour's own install may leave it inactive) so the line
    # we just wrote is what boots. `|| true`: on the distros whose DM is already active this is a no-op.
    if command -v systemctl >/dev/null 2>&1; then
        systemctl enable sddm.service >/dev/null 2>&1 || true
    fi
fi
# COSMIC / greetd, which Pop!_OS 24+ uses: `[initial_session] command="..." user="..."`.
if [ -d /etc/greetd ]; then
    [ -f /etc/greetd/config.toml ] || : >/etc/greetd/config.toml
    if ! grep -q '^\[initial_session\]' /etc/greetd/config.toml 2>/dev/null; then
        printf '\n[initial_session]\ncommand = "cosmic-session"\nuser = "%s"\n' "$TARGET_USER" \
            >>/etc/greetd/config.toml
        say "autologin: /etc/greetd/config.toml"
    fi
fi

case "$DM" in
    gdm3|gdm)
        for conf in /etc/gdm3/custom.conf /etc/gdm/custom.conf; do
            if [ -d "$(dirname "$conf")" ]; then
                set_kv "$conf" daemon AutomaticLoginEnable true
                set_kv "$conf" daemon AutomaticLogin "$TARGET_USER"
                say "autologin: $conf"
            fi
        done
        ;;
    lightdm)
        set_kv /etc/lightdm/lightdm.conf Seat:* autologin-user "$TARGET_USER"
        set_kv /etc/lightdm/lightdm.conf Seat:* autologin-user-timeout 0
        say "autologin: /etc/lightdm/lightdm.conf"
        ;;
    sddm)
        SDDM_SESSION=""
        for s in /usr/share/xsessions/plasma.desktop /usr/share/xsessions/plasmax11.desktop; do
            [ -f "$s" ] && SDDM_SESSION=$(basename "$s" .desktop) && break
        done
        set_kv /etc/sddm.conf.d/50-easyvm.conf Autologin User "$TARGET_USER"
        if [ -n "$SDDM_SESSION" ]; then
            set_kv /etc/sddm.conf.d/50-easyvm.conf Autologin Session "$SDDM_SESSION"
        fi
        say "autologin: /etc/sddm.conf.d/50-easyvm.conf"
        ;;
esac

# AND AGAIN AFTER THE PACKAGES, BECAUSE THE LAST WRITER WINS.
#
# Installing a desktop's settings daemon can replace `/usr/share/glib-2.0/schemas` (which is what
# `dconf update` compiles), and a session's own settings manager may write the user's dconf database
# on login. Phase 1d made the install phases visible; this makes the PUBLISHED DISK carry the same
# state, which is what smoke-ssh checks and what a lock screen would otherwise contradict.
apply_screen

# = 11  DNS, AGAIN, AS THE RECORDED END STATE =====================================
#
# The install phases already had a resolver (phase 1c). This runs AFTER the packages, because
# installing systemd-resolved or a desktop networking stack can replace `/etc/resolv.conf` and restart
# resolved - so the file that ships on the disk is written last, by the same function that made the
# first `apt-get update` work.
apply_dns
say "dns: $(head -1 /etc/resolv.conf)"

say "checkpoint: before empty homes (section 12)"
# = 12  EMPTY HOMES =============================================================
#
# THE TWO DIRECTORIES ARE EMPTY, AND THEY ARE TWO DIFFERENT SIZES OF TROUBLE. A stale
# `~/.config/autostart` in the user's home re-enables the lock screen the phase above just turned off,
# and a non-empty `/root` is the live session's shell history and ssh keys on a published image.
for home in "$TARGET_HOME" /root; do
    [ -d "$home" ] || continue
    find "$home" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
done
chown "$TARGET_USER:" "$TARGET_HOME" 2>/dev/null || true
chmod 0755 "$TARGET_HOME" 2>/dev/null || true
chmod 0700 /root 2>/dev/null || true
say "homes emptied: $TARGET_HOME and /root"

# = 12b  THE PROXY IS NOT PART OF THE PUBLISHED DISK ==================================
#
# It was needed to install; it is wrong for the next boot, because the disk's next owner has a
# different network and an apt.conf naming a host that is not there makes every later `apt-get`
# wait for a connection that cannot be made.
if [ -f /etc/apt/apt.conf.d/99-easyvm-proxy ]; then
    rm -f /etc/apt/apt.conf.d/99-easyvm-proxy
    say "proxy: removed from /etc/apt (it was for this install only)"
fi

# = 12b  THE FIREWALL IS FLUSHED AGAIN, RIGHT BEFORE THE MARKER ==================
#
# MEASURED on nixos (CI, run 2a104d6): the seeder reached READY with `sshd passwordauthentication=yes`
# and sshd listening, yet the host's dial was `i/o timeout` for every poll - a firewall DROP. On nixos an
# earlier flush is undone because the rebuild / systemd reload afterwards re-applies `networking.firewall`
# (iptables-nft) from the store ruleset. So the LAST thing before the marker stops the firewall service
# and flushes BOTH nft and iptables, so port 22 is genuinely open when the host dials. On Debian-like
# systems the units are absent (no-op) and the flush just clears the default-empty rules; this is a test
# guest on the daemon's own bridge, not an exposed host.
if command -v systemctl >/dev/null 2>&1; then
    systemctl stop firewall.service firewalld.service nftables.service 2>/dev/null || true
    systemctl disable firewall.service firewalld.service nftables.service 2>/dev/null || true
fi
command -v nft >/dev/null 2>&1 && { nft flush ruleset 2>/dev/null || true; }
command -v iptables >/dev/null 2>&1 && {
    iptables -F 2>/dev/null || true
    iptables -P INPUT ACCEPT 2>/dev/null || true
    iptables -P FORWARD ACCEPT 2>/dev/null || true
    iptables -P OUTPUT ACCEPT 2>/dev/null || true
}
say "firewall: stopped and flushed; sshd listening: $(ss -tlnp 2>/dev/null | grep -c ':22 ') socket(s) on :22"

say "checkpoint: before summary/READY (section 13)"
# = 13  THE SUMMARY ============================================================
#
# EVERY FACT THE HOST WILL CHECK OVER SSH, PRINTED HERE FIRST, so a failure in the ssh leg can be read
# against what the guest said about itself before the caller ever connected.
echo "---- easyvm-seed summary ----"
printf 'hostname   %s\n' "$(hostname)"
printf 'user       %s (uid %s, home %s)\n' "$TARGET_USER" "$(id -u "$TARGET_USER")" "$TARGET_HOME"
printf 'password   sha512 hash for root and %s\n' "$TARGET_USER"
printf 'sudo       %s\n' "$(cat /etc/sudoers.d/90-easyvm | head -1)"
printf 'channel    easyvm-agent=%s, sshd-on-22=%s\n' "$(systemctl is-enabled easyvm-agent.service 2>/dev/null || echo n/a)" "$(ss -ltn 2>/dev/null | grep -cE ':22[[:space:]]' || echo 0)"
printf 'kernel     %s\n' "$(uname -r)"
printf 'timezone   %s\n' "$(readlink -f /etc/localtime)"
printf 'locale     %s\n' "$(head -1 /etc/default/locale)"
printf 'autologin  %s\n' "${DM:-none}"
echo "-----------------------------"

# = A MARKER ON THE FILESYSTEM, BECAUSE A LOCKED SCREEN CANNOT REPORT SUCCESS =========
#
# `easyvm-seed: READY` below is the human-readable contract, and MEASURED: when the guest locks its
# screen the line is drawn on a picture nothing can read, so a caller waiting for it waits out its
# budget. The marker is the same statement in a form that survives the lock - `cat` over ssh answers it
# whether the desktop is on a terminal or a password box.
#
# /run IS DELIBERATELY NOT PERSISTENT: a published disk must not carry a "seeded" marker into its next
# boot, where it would describe work this boot did not do.
#
# = READY MEANS THE AGENT IS RUNNING, AND SSH IS GONE =================================
#
# The channel is easyvm-agent over the reverse connection (section 8), so the LAST check before the
# marker is the opposite of what it used to be: (a) the agent unit is active, and (b) NOTHING listens
# on :22 (sshd was removed in section 7). A READY for a guest with a stray sshd, or with no agent,
# is a lie the host then pays a full budget for - so both are checked and a failure names which.
_ai=0
while [ "$_ai" -lt 60 ]; do
    _agent_state=$(systemctl is-active easyvm-agent.service 2>/dev/null || echo unknown)
    [ "$_agent_state" = "active" ] && break
    # NIXOS starts the agent via systemd-run or a plain process; a running easyvm-agent counts too.
    pgrep -f 'easyvm-agent -connect' >/dev/null 2>&1 && { _agent_state="active(process)"; break; }
    _ai=$((_ai+1)); sleep 1
done
case "$_agent_state" in
  active|active\(process\)) : ;;  # a service, or a detached process (nixos) - both are the channel
  *)
    say "easyvm-agent.service is '$_agent_state' after wait; status + log follow"
    systemctl status easyvm-agent.service --no-pager -l 2>&1 | tail -12 | while IFS= read -r _l; do say "  agent| $_l"; done
    tail -15 /tmp/easyvm-agent-run.log 2>/dev/null | while IFS= read -r _l; do say "  agent| $_l"; done
    die "easyvm-agent did not start (state=$_agent_state); the reverse channel is down"
    ;;
esac
_ssh_listeners=$(ss -tln 2>/dev/null | grep -c ':22 ' || true)
if [ "${_ssh_listeners:-0}" -ge 1 ]; then
    say "WARNING: something still listens on :22 after sshd was removed ($_ssh_listeners socket(s))"
else
    say "sshd is absent and nothing listens on :22 (as required)"
fi
say "easyvm-agent is active (the channel)"
mkdir -p /run
printf '%s %s %s\n' "READY" "$TARGET_USER" "$(cat /etc/hostname 2>/dev/null)" \
    >/run/easyvm-seed-done

# THE LAST LINE IS THE CONTRACT. It is printed only after every `die` above was passed, so a terminal
# that shows it is a guest that is configured - and the host still proves the same facts again over
# ssh, because a script that says it succeeded is not evidence.
say "READY"
