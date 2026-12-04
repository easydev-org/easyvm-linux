# = easyvm's COMPLETE replacement for /etc/nixos/configuration.nix ======================
#
# WHAT THIS IS AND WHY IT REPLACES THE FILE RATHER THAN PATCHING IT:
# A Calamares nixos disk carries a configuration.nix that already defines `networking.hostName` and
# `time.timeZone` (MEASURED: `networking.hostName = "nixos";` at line 17). Appending another definition
# of the same option is a hard nix error - `attribute 'networking.hostName' already defined` - and hand-
# splicing into the file in shell was fragile. So the original file is MOVED to configuration.base.nix
# and this file takes its place, IMPORTING the base so the boot loader, filesystems, and every other
# Calamares decision are preserved, and using `lib.mkForce` on the handful of options we must own
# (mkForce beats the base's plain definitions, so there is no "already defined" conflict).
#
# THIS FILE IS PUBLISHED TO THE DAEMON SHARE BY THE disk-config STEP and downloaded by the bootstrap,
# which copies it over /etc/nixos/configuration.nix (see seed.sh, the nixos rebuild branch). The host,
# user and resolver are substituted from __TARGET_HOST__ / __BRIDGE_DNS__ before it is published - the
# SAME values the rest of the bootstrap uses, so this file never carries a stale address.
#
# The options declared here are exactly the ones the ssh proof checks, plus what makes the guest
# reachable: hostname, the bridge resolver, time zone, locale, us keyboard, the firewall open (a test
# guest on the daemon's own bridge), passwordless sudo for wheel, and the easyvm-agent service that is
# the ONLY control channel (no sshd, no qemu-guest-agent).
{ config, pkgs, lib, ... }:

{
  imports = [ ./configuration.base.nix ];

  # HOSTNAME. Pure /etc declaration - writes /etc/hostname, which the proof reads. This is NOT a
  # dynamic networking edit (those - useDHCP/nameservers - make switch-to-configuration fail
  # NOPERMISSION), so it is safe and is exactly how nixos sets the name.
  networking.hostName = lib.mkForce "__TARGET_HOST__";

  time.timeZone = lib.mkForce "UTC";

  i18n.defaultLocale = lib.mkForce "en_US.UTF-8";
  i18n.extraLocaleSettings = { LC_ALL = "en_US.UTF-8"; };
  console.keyMap = lib.mkForce "us";

  # NO SSHD: the channel to this guest is easyvm-agent over the reverse connection, not ssh. Removing
  # it here (mkForce, so a Calamares base that enabled it cannot re-enable it) keeps the disk with
  # exactly one control surface.
  services.openssh.enable = lib.mkForce false;

  # NOTE: no networking.* is changed here. switch-to-configuration applies networking edits as a
  # systemd-run service that fails NOPERMISSION on a live interface (measured), so the config changes
  # ONLY non-networking options. The bootstrap flushes the firewall and writes resolv.conf directly.

  security.sudo.wheelNeedsPassword = false;

  # = THE ONLY CONTROL CHANNEL: easyvm-agent DIALS OUT TO THE DAEMON ==================
  # The binary is fetched by the bootstrap to /usr/local/bin/easyvm-agent (a static Linux build) and
  # dials the daemon's bridge listener. Declaring the SERVICE here (not just writing a unit file) is
  # what makes it survive `nixos-rebuild` and start at boot: on nixos /etc/systemd/system is managed by
  # nix, so a hand-written unit there would be wiped. `Restart=always` keeps the reverse channel up.
  #
  # NO qemu-guest-agent (services.qemuGuest) AND NO sshd: the agent is the whole channel.
  systemd.services.easyvm-agent = {
    description = "easyvm-agent - reverse control channel (dials the host at boot)";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      Type = "simple";
      ExecStart = "/usr/local/bin/easyvm-agent -connect __AGENT_HOST__";
      Restart = "always";
      RestartSec = 2;
      # A PATH THE AGENT'S CHILDREN INHERIT. nixos keeps every tool (uname, hostname, awk, id, ss, ...)
      # under /run/current-system/sw/bin, which a systemd service does NOT get by default - without this
      # `exec "hostname"` answers 'command not found'. This is the systemd `Environment=` directive (a
      # plain string), which is definitely a valid serviceConfig option - `environment.PATH` was not and
      # made the whole configuration fail to evaluate, so the unit was never installed.
      Environment = "PATH=/run/current-system/sw/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin";
    };
  };
}