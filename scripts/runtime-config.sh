#!/usr/bin/env bash
# Shared runtime configuration validation for producer shell entrypoints.

parse_boolean_env() {
    local name="$1"
    local default_value="$2"
    local value="${!name:-}"
    local normalized

    if [[ -z "$value" ]]; then
        printf '%s\n' "$default_value"
        return 0
    fi

    normalized=$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')
    case "$normalized" in
        true|false)
            printf '%s\n' "$normalized"
            ;;
        *)
            printf 'ERROR: %s must be true or false (case-insensitive); got %s\n' \
                "$name" "$value" >&2
            return 2
            ;;
    esac
}

# The archive's file name inside the torrent, which says what format the
# source yields. shared/snapshot_name.py holds the same rule for the Python side.
snapshot_name() {
    if [[ "${SNAPSHOT_SOURCE:-upstream}" == nano-node ]]; then
        printf 'nano-ledger-snapshot.ldb.zst\n'
    else
        printf 'nano-ledger-snapshot.7z\n'
    fi
}

# Which systemd manager runs the producer units: the invoking user's, or the
# system one when the units are installed system-wide with their own users.
producer_systemctl() {
    local scope="${PRODUCER_SYSTEMD_SCOPE:-user}"
    case "$scope" in
        user|system)
            systemctl "--${scope}" "$@"
            ;;
        *)
            printf 'ERROR: PRODUCER_SYSTEMD_SCOPE must be user or system; got %s\n' "$scope" >&2
            return 2
            ;;
    esac
}
