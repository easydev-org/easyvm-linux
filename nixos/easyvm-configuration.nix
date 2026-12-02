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
# reachable: hostname, the bridge resolver, time zone, locale, us keyboard, sshd (a plain listening
# daemon, not socket-activated), the firewall open (a test guest on the daemon's own bridge), password
# sudo for the wheel group, and the qemu guest agent.
{ config, pkgs, lib, ... }:

{
  imports = [ ./configuration.base.nix ];

  networking.hostName = lib.mkForce "__TARGET_HOST__";
  networking.nameservers = lib.mkForce [ "__BRIDGE_DNS__" ];

  time.timeZone = lib.mkForce "UTC";

  i18n.defaultLocale = lib.mkForce "en_US.UTF-8";
  i18n.extraLocaleSettings = { LC_ALL = "en_US.UTF-8"; };
  console.keyMap = lib.mkForce "us";

  services.openssh.enable = true;
  # A PLAIN LISTENING DAEMON, NOT SOCKET ACTIVATION: with only `enable = true` nixos may use
  # ssh.socket, and the daemon spawns on the first connection, which the short probe can miss.
  services.openssh.startWhenNeeded = false;
  services.openssh.settings.PasswordAuthentication = true;
  services.openssh.settings.PermitRootLogin = "yes";

  # NIXOS SHIPS ITS FIREWALL ON AND IT DROPS INBOUND 22. The ssh proof needs the port reachable; this is
  # a test guest on the daemon's own bridge, not an exposed host.
  networking.firewall.enable = lib.mkForce false;

  security.sudo.wheelNeedsPassword = false;
  services.qemuGuest.enable = true;
}