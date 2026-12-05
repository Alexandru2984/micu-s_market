#!/usr/bin/env bash

# Release metadata contains only a storage format number, never key material.
mfa_storage_compatible() {
  local current_release="$1" target_release="$2"
  local current_version=0 target_version=0
  if sudo test -f "$current_release/deploy/mfa-storage-version"; then
    current_version="$(sudo cat "$current_release/deploy/mfa-storage-version")" || return 1
  fi
  if sudo test -f "$target_release/deploy/mfa-storage-version"; then
    target_version="$(sudo cat "$target_release/deploy/mfa-storage-version")" || return 1
  fi
  [[ "$current_version" =~ ^[0-9]+$ && "$target_version" =~ ^[0-9]+$ && "$current_version" == "$target_version" ]]
}
